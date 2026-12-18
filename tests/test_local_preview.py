import http.client
import json
import threading
import unittest
from unittest.mock import Mock, patch

from app import local_preview
from rpa_monitor import feishu_view


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.watch = Mock()
        self.watch.snapshot.return_value = {"robots": []}
        self.watch.configure.return_value = {"enabled": False}
        self.srv = local_preview.Preview(b"connect-src 'none'", self.watch)
        threading.Thread(target=self.srv.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)

    def fetch(self, path, value=None, **headers):
        cli = http.client.HTTPConnection(self.srv.host, timeout=3)
        self.addCleanup(cli.close)
        fields = {"Origin": self.srv.origin, "X-Sentinel": self.srv.key, "Content-Type": "application/json"}
        fields.update(headers)
        cli.request("GET" if value is None else "POST", path,
                    None if value is None else json.dumps(value), fields)
        response = cli.getresponse()
        self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
        self.assertEqual(response.getheader("Cache-Control"), "no-store")
        return response.status, response.read()

    def test_no_private_data_on_get(self):
        self.assertEqual(self.fetch("/"), (200, b"connect-src 'self'"))
        for path in ["/api/robots", "/api/watch", "/.env", "/../data/settings.json"]:
            self.assertEqual(self.fetch(path)[0], 404)
        self.assertFalse(self.watch.mock_calls)

    def test_reject_bad_origin_key_host_and_body(self):
        for fields in [{"Origin": "null"}, {"Origin": "https://example.org"}, {"X-Sentinel": ""},
                       {"X-Sentinel": "invalid"}, {"Host": "localhost"}]:
            self.assertEqual(self.fetch("/api/watch", {}, **fields)[0], 403)
        self.assertEqual(self.fetch("/api/watch", {}, **{"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.fetch("/api/watch", ["invalid"])[0], 400)
        self.assertEqual(self.fetch("/api/watch", {"size": "x" * 1050000})[0], 413)
        self.assertEqual(self.fetch("/api/other", {})[0], 404)
        self.assertFalse(self.watch.mock_calls)

    def test_read_does_not_call_monitor_or_save(self):
        self.assertEqual(self.fetch("/api/ping", {})[0], 200)
        self.assertEqual(self.fetch("/api/robots", {"refresh": True})[0], 200)
        self.watch.snapshot.assert_called_once_with(refresh=True)
        self.watch.tick.assert_not_called()
        self.watch.configure.assert_not_called()
        self.assertEqual(self.fetch("/api/watch", {"enabled": False})[0], 400)
        self.assertEqual(self.fetch("/api/watch", {"enabled": False, "revision": 0})[0], 200)
        self.watch.configure.assert_called_once_with({"enabled": False, "revision": 0})
        self.assertTrue(self.srv.changed.is_set())

    def test_cli_routes_reject_arbitrary_parameters(self):
        self.assertEqual(self.fetch("/api/feishu", {"month": "2026-12 --help"})[0], 400)
        with patch.object(local_preview, "check_feishu", return_value={"version": "1.0.0"}) as check:
            code, raw = self.fetch("/api/feishu", {"month": "2026-12", "command": "other"})
            check.assert_called_once_with("2026-12")
            self.assertEqual((code, json.loads(raw)), (200, {"version": "1.0.0"}))
        self.watch.snapshot.side_effect = OSError("private data")
        self.assertEqual(self.fetch("/api/robots", {}), (503, b"null"))


class FeishuTests(unittest.TestCase):
    def test_days_exclude_other_months_and_preserve_conflicts(self):
        def row(d, title):
            return {"start_time": {"date": d}, "summary": title}
        items = [row("2026-11-30", "上班"), row("2026-12-01", "上班"), row("2026-12-01", "休假"),
                 row("2026-12-02", "不上班"), row("2026-12-03", "班次"), row("2026-12-04", "其他"),
                 dict(row("2026-12-05", "上班"), status="cancelled")]
        self.assertEqual(feishu_view._days(items, "2026-12"),
                         {"2026-12-01": "未知", "2026-12-02": "休息", "2026-12-03": "上班"})

    def test_missing_cli_expired_login_and_no_external_avatar(self):
        with patch.object(feishu_view, "_command", return_value=[]):
            self.assertIn("未找到", feishu_view.check_feishu("2026-12")["error"])
        with patch.object(feishu_view, "_command", return_value=["test"]), \
                patch.object(feishu_view, "_cli", side_effect=["v1.2.3", RuntimeError("private data")]):
            result = feishu_view.check_feishu("2026-12")
            self.assertEqual(result["version"], "1.2.3")
            self.assertIn("登录", result["error"])
            self.assertNotIn("private data", str(result))
        with patch.object(feishu_view, "build_opener") as connect:
            for url in ["https://example.org/a", "file:///a", "http://a.feishucdn.com",
                        "https://a.feishucdn.com.example.org"]:
                self.assertEqual(feishu_view._avatar(url), "")
            connect.assert_not_called()

    def test_partial_calendar_never_shows_workdays(self):
        replies = ["1.2.3", json.dumps({"data": {"user": {"name": "Example", "open_id": "demo"}}}),
                   json.dumps({"data": {"has_more": True, "items": []}})]
        with patch.object(feishu_view, "_command", return_value=["test"]), \
                patch.object(feishu_view, "_cli", side_effect=replies), \
                patch.object(feishu_view, "env", return_value="example"):
            out = feishu_view.check_feishu("2026-12")
            self.assertIn("排班读取失败", out["error"])
            self.assertFalse(out["days"])
            self.assertNotIn("open_id", out)
