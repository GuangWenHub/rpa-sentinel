"""Loopback handoff with optional, read-scoped renewal from the paired tab."""

import json
import re
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Empty, Queue
from threading import Condition, Lock, Thread
from time import monotonic

from .browser_identity import DesktopIdentity
from .plan_timeout import (ConsoleRateLimited, ConsoleReadError, ConsoleSession, LoginExpired,
                           PLAN_READ_PATHS, ProjectedPlan)

EXTENSION_ORIGIN = "chrome-extension://mjdnaijdnbpkeejkkkplbeoepdabidlk"
PORT = 38439
PLAN_ID = re.compile(r"[0-9a-fA-F-]{36}")


def record_plan(row):
    raw = (row or {}).get("raw") or {}
    job = raw.get("job") or {} if (row or {}).get("wrapped") else raw
    plan_id = job.get("scheduleUuid")
    name = job.get("taskName")
    if isinstance(plan_id, str) and PLAN_ID.fullmatch(plan_id):
        return {"id": plan_id, "name": name if isinstance(name, str) else ""}
    if isinstance(name, str) and name.strip() and not job.get("isAdvancedTask"):
        return {"id": None, "name": name}
    return None


class PlanBrowserBridge:
    def __init__(self, plan, port=PORT):
        self.results = Queue(maxsize=1)
        self.nonce = secrets.token_urlsafe(24)
        self.lock = Lock()
        self.completed = False
        self.watch_id = None
        self.tab_id = None
        self.renewal_nonce = None
        self.closed = False
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.connection.settimeout(3)

            def log_message(self, *_):
                pass

            def reply(self, code, payload):
                body = json.dumps(payload, ensure_ascii=False).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", EXTENSION_ORIGIN)
                self.end_headers()
                self.wfile.write(body)

            def authorized(self):
                return (self.headers.get("Origin") == EXTENSION_ORIGIN
                        and self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}")

            def do_OPTIONS(self):
                if not self.authorized():
                    self.send_error(403)
                    return
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", EXTENSION_ORIGIN)
                self.send_header("Access-Control-Allow-Methods", "POST")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")
                self.send_header("Access-Control-Allow-Private-Network", "true")
                self.end_headers()

            def do_POST(self):
                # Drain the bounded request before replying or closing the
                # connection. Windows can reset sockets with unread POST data.
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                    limit = 2_000_000 if self.path == "/read-result" else 32768
                    if not 0 <= size <= limit or self.headers.get("Transfer-Encoding"):
                        raise ValueError()
                    raw = self.rfile.read(size)
                    if len(raw) != size:
                        raise ValueError()
                except (ValueError, OSError):
                    self.send_error(400)
                    return
                if not self.authorized():
                    self.send_error(403)
                    return
                if plan is None:
                    try:
                        data = json.loads(raw)
                        if not isinstance(data, dict):
                            raise ValueError()
                        code, response = bridge.read_message(self.path, data)
                    except (ValueError, OSError):
                        code, response = 400, {}
                    self.reply(code, response)
                    return
                if self.path == "/plan":
                    with bridge.lock:
                        if bridge.completed:
                            self.reply(409, {})
                            return
                        self.reply(200, {**plan, "nonce": bridge.nonce})
                    return
                if self.path not in ("/result", "/watch", "/renew"):
                    self.send_error(404)
                    return
                try:
                    body = json.loads(raw)
                    if not isinstance(body, dict):
                        raise ValueError()
                except (ValueError, OSError):
                    self.reply(400, {})
                    return
                with bridge.lock:
                    code, response = bridge._accept(self.path, body, plan)
                self.reply(code, response)

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def _accept(self, path, body, plan):
        if self.closed:
            return 409, {}
        tab_id = body.get("tabId")
        if path == "/result":
            if self.completed:
                return 409, {}
            result = body.get("result")
            if body.get("nonce") != self.nonce or not isinstance(result, dict):
                return 400, {}
            self.completed = True
            response = {"ok": True}
            if (plan.get("allowReadRenewal") is True and plan.get("authOnly") is True
                    and result.get("session") and type(tab_id) is int and tab_id >= 0):
                self.tab_id = tab_id
                self.watch_id = secrets.token_urlsafe(24)
                response["watch"] = self.watch_id
            self.results.put_nowait(result)
            return 200, response

        if (not self.watch_id or body.get("watch") != self.watch_id
                or type(tab_id) is not int or tab_id != self.tab_id):
            return 403, {}
        if path == "/watch":
            # The extension checks the original proof before handing anything
            # to this port again. A later listener cannot resume this pairing.
            return 200, {"proof": self.nonce, "request": self.renewal_nonce}
        if not self.renewal_nonce or body.get("nonce") != self.renewal_nonce:
            return 409, {}
        result = body.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("session"), dict):
            return 400, {}
        self.renewal_nonce = None
        self.results.put_nowait(result)
        return 200, {"ok": True}

    def request_renewal(self):
        with self.lock:
            if self.closed or not self.watch_id or not self.results.empty():
                return False
            if not self.renewal_nonce:
                self.renewal_nonce = secrets.token_urlsafe(24)
            return True

    def result(self):
        try:
            return self.results.get_nowait()
        except Empty:
            return None

    def close(self):
        with self.lock:
            self.closed = True
            self.watch_id = self.renewal_nonce = None
            self.result()
        self.server.shutdown()
        self.server.server_close()


class BrowserUnavailable(Exception):
    """Stop the batch, never count a transport failure as a missing plan."""


class ReadBridge(PlanBrowserBridge):
    """Each signed challenge covers one bounded, replayable read, never a login grant."""

    allowed_paths = PLAN_READ_PATHS
    channel = "plans"

    def __init__(self, port=PORT, *, identity=None, retry_until=0):
        self.retry_until = retry_until
        self.identity = identity or DesktopIdentity()
        self.condition = Condition()
        self.pending = self.answer = self.owner = None
        self.lease = 0
        try:
            super().__init__(None, port)
        except Exception:
            self.identity.close()
            raise

    def read_message(self, path, data):
        with self.condition:
            if self.closed:
                return 409, {}
            if path == "/read-next":
                challenge = data.get("challenge")
                if not isinstance(challenge, str) or not re.fullmatch("[0-9a-f-]{36}", challenge):
                    return 400, {}
                self.condition.wait_for(lambda: self.closed or (
                    self.pending and not self.answer and monotonic() >= self.lease), 1.5)
                if self.closed or not self.pending or self.answer or monotonic() < self.lease:
                    return 200, {}
                self.owner = secrets.token_urlsafe(24)
                self.lease = monotonic() + 26
                message = json.dumps(dict(self.pending, challenge=challenge, owner=self.owner),
                                     separators=(",", ":"), ensure_ascii=False)
                return 200, {"message": message, "signature": self.identity.sign(message)}
            if path not in ("/read-result", "/read-active"):
                return 404, {}
            if (not self.pending or not self.owner or self.answer or data.get("id") != self.pending["id"]
                    or data.get("owner") != self.owner):
                return 409, {}
            if path == "/read-result":
                result = data.get("result")
                if not isinstance(result, dict) or not result or "session" in result:
                    return 400, {}
                self.answer = result
                self.condition.notify_all()
            return 200, {"ok": True}

    def exchange(self, path, payload, query, stop, timeout=75):
        if path not in self.allowed_paths:
            raise PermissionError("自动连接仅可读取计划与历史")
        with self.condition:
            if self.pending or self.closed or stop.is_set():
                raise BrowserUnavailable()
            deadline = monotonic() + timeout
            if self.retry_until:
                deadline = min(deadline, self.retry_until)
                if deadline <= monotonic():
                    raise BrowserUnavailable("offline")
            self.pending = dict(id=secrets.token_urlsafe(24), path=path, payload=payload, query=query,
                                channel=self.channel)
            self.lease = 0
            self.condition.notify_all()
            try:
                while not self.closed and not stop.is_set():
                    if self.answer:
                        return self.answer
                    left = deadline - monotonic()
                    if left <= 0:
                        break
                    self.condition.wait(min(0.25, left))
                raise BrowserUnavailable("offline")
            finally:
                self.pending = self.answer = self.owner = None
                self.condition.notify_all()

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()
        super().close()
        self.identity.close()


class BrowserReadSession(ConsoleSession):
    """Token-free desktop adapter for the same paginated query contract."""
    read_only = True
    history_rate_wait = None

    def __init__(self, bridge, stop):
        self.bridge, self.stop = bridge, stop
        self.context = None
        self.recovered = None

    def clear(self):
        self.bridge = None

    def _request_once(self, path, payload=None, query=None, *, envelope=False):
        if not self.bridge:
            raise BrowserUnavailable()
        result = self.bridge.exchange(path, payload, query, self.stop)
        code = str(result.get("code", ""))
        if code == "401":
            raise LoginExpired()
        if code == "429":
            raise ConsoleRateLimited(result.get("retryAfter"))
        if code in ("manual", "paused", "missing"):
            raise BrowserUnavailable(code)
        if code != "200" or result.get("success") is not True:
            raise ConsoleReadError(code, transient=code in ("network", "408", "500", "502", "503", "504"))
        context = result.get("context")
        if not isinstance(context, str) or not context:
            raise BrowserUnavailable()
        if self.context is not None and self.context != context:
            # Recheck plan scope and configuration before consuming data after a tab change.
            raise LoginExpired()
        self.context = context
        if self.recovered:
            self.bridge.retry_until = 0
            self.recovered()
            self.recovered = None
        return result if envelope else result.get("data")

    def read(self, schedule_id):
        plan = super().read(schedule_id)
        fingerprints = [plan.pop(k, None) for k in ("criticalHash", "benignHash")]
        if not all(isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h) for h in fingerprints):
            raise ValueError("未核实配置摘要")
        projected = ProjectedPlan(plan)
        projected.critical, projected.benign = fingerprints
        return projected
