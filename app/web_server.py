"""Restricted loopback transport for the trusted local build only."""
from __future__ import annotations

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import threading
import time
from rpa_monitor.feishu_view import check_feishu
from rpa_monitor.web_service import ROUTES
from rpa_monitor.storage import record_diagnostic


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *args):
        pass

    def reply(self, status, value=None, *, html=False):
        raw = value if html else json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'; object-src 'none'")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path != "/" or self.headers.get("Host") != self.server.host:
            return self.reply(404)
        self.reply(200, self.server.html, html=True)

    def finish(self):
        # Reply before discarding a rejected upload. Windows can reset a
        # socket with unread data, losing even a correctly returned 413.
        if getattr(self, "_reject_body", False):
            try:
                self.connection.settimeout(0.15)
                self.rfile.read(2 * 1024 * 1024)
            except OSError:
                pass
        super().finish()

    def do_POST(self):
        self._reject_body = True
        srv = self.server
        if self.headers.get_all("Host") != [srv.host] or self.headers.get_all("Origin") != [srv.origin]:
            return self.reply(403)
        credentials = self.headers.get_all("X-Sentinel", [])
        if len(credentials) != 1:
            return self.reply(403)
        session = self.path == "/api/session"
        if not session and not secrets.compare_digest(credentials[0].encode(), srv.key.encode()):
            return self.reply(403)
        if self.headers.get_content_type() != "application/json" or "Transfer-Encoding" in self.headers:
            return self.reply(415)
        try:
            if len(self.headers.get_all("Content-Length", [])) != 1:
                return self.reply(400)
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024 * 1024:
                return self.reply(413)
            self._reject_body = False
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                return self.reply(400)
        except (ValueError, TypeError, RecursionError):
            return self.reply(400)
        # No business work before admission. A slow upload cannot block exit.
        with srv.activity() as accepted:
            if not accepted:
                return self.reply(503, {"error": "后台正在退出，请重新打开控制台"})
            if session:
                if not srv.redeem(credentials[0]):
                    return self.reply(403)
                return self.reply(200, {"key": srv.key})
            self.handle_json(body)

    def handle_json(self, body):
        srv = self.server
        try:
            if self.path == "/api/ping":
                value = {}
            elif self.path == "/api/feishu":
                epoch = srv.service.views.epoch
                with srv.cli_lock:
                    value = check_feishu(body.get("month"))
                    srv.service.views.remember("feishu", {}, value, epoch)
            elif self.path == "/api/robots":
                epoch = srv.service.views.epoch
                value = srv.watch.snapshot(refresh=body.get("refresh") is True)
                if body.get("poll") is not True:
                    srv.service.views.remember("robots", {}, value, epoch)
            elif self.path == "/api/watch":
                epoch = srv.service.views.epoch
                if type(body.get("revision")) is not int:
                    return self.reply(400)
                value = srv.watch.configure(body)
                srv.service.views.remember("robots", {}, value, epoch)
                srv.changed.set()
            elif self.path.startswith("/api/") and self.path[5:] in ROUTES:
                try:
                    value = srv.service.handle(self.path[5:], body)
                except ValueError as exc:
                    # User-facing validation errors only. Never echo submitted JSON.
                    text = str(exc)
                    if not text or len(text) > 140 or text.isascii() or any(c in text for c in ('"', "'", '{', '/', '\\', '\n')):
                        text = "输入或当前状态无效，请刷新后核对"
                    return self.reply(409, {"error": text})
            else:
                return self.reply(404)
        except (ValueError, TypeError, RecursionError):
            return self.reply(400)
        except Exception as exc:
            return self.reply(503, {"error": "请求未完成，诊断编号 " + record_diagnostic("web:request", exc)})
        self.reply(200, value)


class WebServer(ThreadingHTTPServer):
    def __init__(self, html, watch, service):
        self.service = service
        self.idle = threading.Lock()
        self.calls = 0
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = "127.0.0.1:" + str(self.server_port)
        self.origin = "http://" + self.host
        self.key = secrets.token_urlsafe(32)
        self.html = html.replace(b"connect-src 'none'", b"connect-src 'self'", 1)
        self.watch = watch
        self.cli_lock = threading.Lock()
        self.changed = threading.Event()
        self._tickets = {}

    def issue_ticket(self):
        """The address bar may contain a short-lived ticket, never the service key."""
        with self.idle:
            now = time.monotonic()
            self._tickets = {k: expiry for k, expiry in self._tickets.items() if expiry > now}
            if len(self._tickets) >= 16:
                del self._tickets[next(iter(self._tickets))]
            ticket = secrets.token_urlsafe(32)
            self._tickets[ticket] = now + 60
            return ticket

    def redeem(self, ticket):
        with self.idle:
            return self._tickets.pop(ticket, 0) > time.monotonic()

    @contextmanager
    def activity(self):
        """Admit a request or robot poll atomically with the tray's exit check."""
        with self.idle:
            accepted = not self.service.closing.is_set()
            if accepted:
                self.calls += 1
        try:
            yield accepted
        finally:
            if accepted:
                with self.idle:
                    self.calls -= 1

    def handle_error(self, request, client_address):
        # Never emit request details from the private loopback service.
        pass

    def monitor(self, stop):
        while not stop.is_set():
            self.changed.clear()
            with self.activity() as accepted:
                if not accepted:
                    return
                try:
                    self.watch.tick()
                except Exception as exc:
                    record_diagnostic("web:robots", exc)
            # Align with minute boundaries, including the 18:00 check after a slow poll.
            self.changed.wait(30.25 - time.time() % 30)
