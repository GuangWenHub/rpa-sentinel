"""Loopback-only bridge for the optional Windows preview. Does not start a patrol."""
from __future__ import annotations

import ctypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
import threading
import time
import webbrowser

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "src"))
from rpa_monitor.feishu_view import check_feishu
from rpa_monitor.robot_watch import RobotWatch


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

    def do_POST(self):
        srv = self.server
        if (self.headers.get("Host") != srv.host or self.headers.get("Origin") != srv.origin
                or not secrets.compare_digest(self.headers.get("X-Sentinel", "").encode(), srv.key.encode())):
            return self.reply(403)
        if self.headers.get_content_type() != "application/json" or "Transfer-Encoding" in self.headers:
            return self.reply(415)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024 * 1024:
                return self.reply(413)
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                return self.reply(400)
            srv.active = time.monotonic()
            if self.path == "/api/ping":
                value = {}
            elif self.path == "/api/feishu":
                with srv.cli_lock:
                    value = check_feishu(body.get("month"))
            elif self.path == "/api/robots":
                value = srv.watch.snapshot(refresh=body.get("refresh") is True)
            elif self.path == "/api/watch":
                if type(body.get("revision")) is not int:
                    return self.reply(400)
                value = srv.watch.configure(body)
                srv.changed.set()
            else:
                return self.reply(404)
        except (ValueError, TypeError, RecursionError):
            return self.reply(400)
        except Exception:
            return self.reply(503)
        self.reply(200, value)


class Preview(ThreadingHTTPServer):
    def __init__(self, html, watch):
        super().__init__(("127.0.0.1", 0), Handler)
        self.host = "127.0.0.1:" + str(self.server_port)
        self.origin = "http://" + self.host
        self.key = secrets.token_urlsafe(32)
        self.html = html.replace(b"connect-src 'none'", b"connect-src 'self'", 1)
        self.watch = watch
        self.cli_lock = threading.Lock()
        self.changed = threading.Event()
        self.active = time.monotonic()

    def handle_error(self, request, client_address):
        # Never emit request details from the private loopback service.
        pass

    def monitor(self, stop):
        while not stop.is_set():
            self.changed.clear()
            self.watch.tick()
            # Align with minute boundaries, including the 18:00 check after a slow poll.
            self.changed.wait(30.25 - time.time() % 30)


def main():
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.SetEvent.argtypes = kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    event = kernel.CreateEventW(None, False, False, "Local\\RpaSentinelWebPreviewV1")
    if not event:
        raise OSError()
    try:
        if ctypes.get_last_error() == 183:
            kernel.SetEvent(event)
            return
        html = (BASE / "web" / "dist" / "index.html").read_bytes()
        with Preview(html, RobotWatch()) as srv:
            stop = threading.Event()
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            worker = threading.Thread(target=srv.monitor, args=(stop,), daemon=True)
            worker.start()
            while True:
                srv.active = time.monotonic()
                webbrowser.open(srv.origin + "/#sentinel=" + srv.key)
                while kernel.WaitForSingleObject(event, 5000) != 0:
                    if time.monotonic() - srv.active > 240 and not srv.watch.snapshot()["enabled"]:
                        srv.shutdown()
                        stop.set()
                        srv.changed.set()
                        worker.join(timeout=3)
                        return
    finally:
        kernel.CloseHandle(event)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        ctypes.windll.user32.MessageBoxW(None, "本机预览启动失败，请检查虚拟环境和 Web 构建。", "RPA 异常哨兵", 16)
