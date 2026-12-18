import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from rpa_monitor import ai_backend, codex_ai, config


class BackendTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.response = (200, {"choices": [{"message": {"content": "OK"}}]})
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.requests.append((self.path, self.headers.get("Authorization"), payload))
                status, body = test.response
                self.send_response(status)
                if status == 307:
                    self.send_header("Location", "/unexpected")
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}/v1"

    def test_probe_sends_only_test_text_and_errors_do_not_echo_body(self):
        self.assertEqual(ai_backend.test_connection(self.base, "mock-model", "dummy-secret"), {"ok": True})
        path, auth, payload = self.requests[0]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(auth, "Bearer dummy-secret")
        self.assertEqual(payload["messages"], [{"role": "user", "content": "Reply only with OK."}])
        for code in (401, 429, 307):
            self.response = (code, {"error": "dummy-secret"})
            with self.assertRaisesRegex(ai_backend.AIUnavailable, f"HTTP {code}") as error:
                ai_backend.test_connection(self.base, "mock-model", "dummy-secret")
            self.assertNotIn("dummy-secret", str(error.exception))
        self.assertEqual(len(self.requests), 4)

    def test_selected_api_uses_saved_key_validates_types_and_never_calls_cli(self):
        settings = {"ai_backend": "api", "ai_api_model": "mock-model", "ai_api_base_url": self.base}
        analysis = dict(summary="test dummy-secret", likely_causes=[], suggestions=[],
                        evidence_sufficient=False, allow_retry=False, retry_reason="", risk="low")
        with patch.object(ai_backend, "read_key", return_value="dummy-secret") as key, \
                patch.object(codex_ai, "run_structured") as cli, tempfile.TemporaryDirectory() as folder:
            screenshot = Path(folder) / "sample.png"
            screenshot.write_bytes(b"test image")
            self.response = (200, {"choices": [{"message": {"content": json.dumps(analysis)}}]})
            result, model = ai_backend.complete_structured("only this sample", codex_ai.SCHEMA, str(screenshot), settings=settings)
            self.assertEqual(model, "mock-model")
            self.assertNotIn("dummy-secret", result["summary"])
            self.assertEqual(self.requests[0][2]["messages"][0]["content"][1]["type"], "image_url")
            analysis["allow_retry"] = "false"
            self.response = (200, {"choices": [{"message": {"content": json.dumps(analysis)}}]})
            with self.assertRaisesRegex(ai_backend.AIUnavailable, "字段或类型"):
                ai_backend.complete_structured("test", codex_ai.SCHEMA, settings=settings)
            key.assert_called_with(self.base)
            cli.assert_not_called()

    def test_legacy_cli_and_round_trip_keep_key_outside_json(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(config, "SETTINGS_FILE", Path(folder) / "settings.json"), \
                patch.object(config, "ensure_layout"), patch.object(config, "save_codex_model"), \
                patch.object(ai_backend, "save_key") as secure_store, patch.object(codex_ai, "run_structured") as cli:
            config.SETTINGS_FILE.write_text('{"paused":true}', encoding="utf-8")
            self.assertEqual(config.load_settings()["ai_backend"], "cli")
            ai_backend.complete_structured("prompt", codex_ai.SCHEMA)
            cli.assert_called_once_with("prompt", codex_ai.SCHEMA, "")
            value = {"ai_backend": "api", "ai_api_base_url": self.base + "/", "ai_api_model": "mock-model"}
            config.save_settings(value, api_key="dummy-secret")
            secure_store.assert_called_once_with(self.base, "dummy-secret")
            self.assertNotIn("dummy-secret", config.SETTINGS_FILE.read_text(encoding="utf-8"))
            saved = config.load_settings()
            self.assertEqual(saved["ai_backend"], "api")
            config.save_settings({**saved, "ai_backend": "cli"})
            self.assertEqual(config.load_settings()["ai_api_base_url"], self.base)
