"""Web configuration and report tests use temporary files, no network or credential store."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from rpa_monitor import ai_backend, config, storage, web_settings


class WebSettingsTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings = self.root / "settings.json"
        self.env = self.root / ".env"
        self.enterContext(patch.multiple(config, DATA_DIR=self.root, ENV_FILE=self.env,
                                         SETTINGS_FILE=self.settings, AUTOMATION_DIR=self.root,
                                         SCREENSHOT_DIR=self.root / "screenshots"))
        self.enterContext(patch.object(storage, "DATA_DIR", self.root))
        self.enterContext(patch.object(config, "codex_models", side_effect=lambda name: [name]))
        self.handle = web_settings.WebSettings().handle

    def get(self):
        return self.handle("settings", {})

    def payload(self, **values):
        snapshot = self.get()
        return {"revision": snapshot["revision"], "values": {**snapshot["values"], **values}}

    def test_strict_schema_and_optimistic_save(self):
        self.settings.write_text('{"paused":true,"hidden_columns":["status"],"extra":"internal"}')
        self.assertNotIn("internal", json.dumps(self.get()))
        request = self.payload(web_start_page="机器人状态", start_time="08:31", max_auto_retries=3,
                               loop_task_names=["  报表  ", "报表"], read_roster=False)
        result = self.handle("save-settings", request)
        self.assertEqual(result["values"]["loop_task_names"], ["报表"])
        saved = config.load_settings()
        self.assertEqual(saved["web_start_page"], "机器人状态")
        self.assertTrue(saved["paused"])
        self.assertFalse(saved["read_roster"])
        self.assertEqual(saved["hidden_columns"], ["status"])
        with self.assertRaisesRegex(ValueError, "已变化"):
            self.handle("save-settings", request)
        for change in [dict(frequency_minutes=False), dict(recovery_batch_size=0), dict(end_time="27:00"),
                       dict(start_time="20:30"), dict(retry_blacklist=[None]), dict(ai_auto_retry=1),
                       dict(paused=False), dict(max_auto_retries=4), dict(web_start_page="URL")]:
            with self.assertRaises(ValueError):
                self.handle("save-settings", self.payload(**change))
        self.assertTrue(config.load_settings()["paused"])

    def test_secret_pair_preserves_unrelated_lines_and_detects_external_change(self):
        old = "\ufeff# 备注\r\nUNRELATED=other\r\nYINGDAO_ACCESS_KEY_ID = old-value\r\n"
        self.env.write_bytes(old.encode())
        snapshot = self.get()
        self.assertFalse(snapshot["shadowReady"])
        request = {"revision": snapshot["revision"], "shadow": {"id": "fresh-id", "secret": "private-A+="}}
        result = self.handle("save-settings", request)
        self.assertTrue(result["shadowReady"])
        self.assertNotIn("fresh-id", str(result))
        self.assertNotIn("private-A", str(result))
        self.assertEqual(self.env.read_bytes(), (old.replace("old-value", "fresh-id") +
                                                "YINGDAO_ACCESS_KEY_SECRET=private-A+=\r\n").encode())
        self.assertFalse(self.settings.exists())
        self.env.write_bytes(b"OTHER=new")
        with self.assertRaisesRegex(ValueError, "已变化"):
            self.handle("save-settings", {**request, "revision": result["revision"]})
        self.assertEqual(self.env.read_bytes(), b"OTHER=new")

    def test_secret_pair_rejects_injection_duplicates_and_alternate_hosts(self):
        for old, secret in [("", "first\nOTHER=changed"), ("YINGDAO_API_BASE_URL=https://not-allowed.invalid", "x"),
                            ("YINGDAO_ACCESS_KEY_ID=one\nYINGDAO_ACCESS_KEY_ID=two", "x")]:
            self.env.write_text(old)
            with self.assertRaises(ValueError):
                self.handle("save-settings", {"revision": self.get()["revision"],
                                              "shadow": {"id": "abc", "secret": secret}})
            self.assertEqual(self.env.read_text(), old)

    def test_api_key_goes_only_to_credential_store(self):
        base = "https://example.invalid/v1"
        request = self.payload(ai_backend="api", ai_api_model="demo", ai_api_base_url=base + "/")
        with patch.object(ai_backend, "save_key") as save:
            result = self.handle("save-settings", {**request, "key": "unique-demo-key"})
            save.assert_called_once_with(base, "unique-demo-key")
        self.assertNotIn("unique-demo-key", json.dumps(result))
        self.assertNotIn("unique-demo-key", self.settings.read_text(encoding="utf-8"))
        with patch.object(ai_backend, "read_key", return_value="demo") as read:
            self.handle("save-settings", self.payload(frequency_minutes=15))
            read.assert_called_once_with(base)
        self.handle("save-settings", self.payload(ai_backend="cli", codex_model="test-model"))
        self.assertEqual(config.env("CODEX_MODEL"), "test-model")
        self.assertEqual(config.load_settings()["ai_api_base_url"], base)

    def test_upgrade_modes_and_plugin_probe(self):
        self.settings.write_text('{"frequency_minutes":20}')
        self.assertEqual(self.get()["values"]["yingdao_connection"], "fallback")
        for mode in ("key", "plugin", "fallback"):
            saved = self.handle("save-settings", self.payload(yingdao_connection=mode))
            self.assertEqual(saved["values"]["yingdao_connection"], mode)
            config.save_settings({"frequency_minutes": 20})
            self.assertEqual(config.load_settings()["yingdao_connection"], mode)
        with self.assertRaises(ValueError):
            self.handle("save-settings", self.payload(yingdao_connection="unsafe"))
        with patch.object(web_settings, "plugin_version", return_value={"version": "1.6.0", "patrol": True}) as check:
            with self.assertRaises(ValueError):
                self.handle("plugin-version", {"url": "bad"})
            self.assertEqual(self.handle("plugin-version", {})["version"], "1.6.0")
            check.assert_called_once_with()

    def test_confirmed_cli_initialization_never_echoes_output_or_switches_backend(self):
        with patch.object(web_settings.codex_ai, "initialize_analysis_session") as run:
            for args in ({}, {"confirmed": 1}, {"confirmed": True, "prompt": "extra"}):
                with self.assertRaises(ValueError):
                    self.handle("init-ai", args)
            self.settings.write_text('{"ai_backend":"api"}')
            with self.assertRaisesRegex(ValueError, "CLI"):
                self.handle("init-ai", {"confirmed": True})
            run.assert_not_called()
            self.settings.write_text('{}')
            run.side_effect = ai_backend.AIUnavailable("private-output")
            with self.assertRaises(ValueError) as caught:
                self.handle("init-ai", {"confirmed": True})
            self.assertNotIn("private-output", str(caught.exception))
            run.side_effect = None
            run.return_value = {"ok": True, "schemaValidated": True, "extra": "private-output"}
            self.assertEqual(set(self.handle("init-ai", {"confirmed": True})), {"message"})

    def test_test_connection_sends_no_business_payload(self):
        request = {"base": "https://example.invalid/v1", "model": "model", "key": "fake-key"}
        with patch.object(ai_backend, "_chat", return_value="ok") as send:
            with self.assertRaises(ValueError):
                self.handle("test-ai", {**request, "system": "something"})
            self.assertTrue(self.handle("test-ai", request)["ok"])
            send.assert_called_once_with(request["base"], "model", "fake-key", "Reply only with OK.", probe=True)
        self.assertFalse(self.settings.exists())

    def test_stats_follow_shared_rules_and_cache_preview(self):
        rows = [{"jobUuid": str(n), "taskName": name, "status": outcome, "triggerTime": "2026-01-02 12:00:00"}
                for n, (name, outcome) in enumerate([("10min_报表", "error"), ("日报", "finish"), ("甲", "error")])]
        storage.write_json("run_records.json", rows)
        snapshot = self.get()
        self.assertEqual(snapshot["autoLoops"], ["10min_报表"])
        interval = {"start": "2026-01-01", "end": "2026-01-31"}
        before = self.handle("stats", interval)
        self.assertEqual(before["summary"]["failure"], 2)
        cache = self.handle("clear-stats", {})
        rules = {"revision": before["revision"], "rules": {**before["rules"], "exclude_loops": True}}
        self.handle("stats-rules", rules)
        with self.assertRaises(ValueError):
            self.handle("stats-rules", rules)
        after = self.handle("stats", {**interval, "selected": ["日报", "10min_报表"]})
        self.assertEqual(after["summary"]["failure"], 0)
        self.assertEqual(after["summary"]["successRate"], 100)
        self.assertEqual(len(after["trends"]["day"]), 31)
        self.assertEqual(after["excludedLoops"], 1)
        with self.assertRaises(ValueError):
            self.handle("clear-stats", {"confirm": True, "version": cache["version"]})
        preview = self.handle("clear-stats", {})
        with self.assertRaises(ValueError):
            self.handle("clear-stats", {"version": preview["version"]})
        self.assertEqual(self.handle("clear-stats", {"version": preview["version"], "confirm": True}), {"cleared": 2})
        self.assertEqual(storage.read_json("run_records.json", []), rows)
        self.assertTrue((self.root / "execution_history.json").exists())

    def test_invalid_history_and_api_profile_do_not_break_other_settings(self):
        self.settings.write_text('{"ai_api_base_url":"https://example.invalid?key=not-for-ui"}')
        (self.root / "run_records.json").write_text("not-json")
        view = self.get()
        self.assertNotIn("not-for-ui", str(view))
        self.assertEqual(view["names"], [])
        self.assertEqual(len(view["warnings"]), 2)

    def test_corrupt_setting_values_cannot_break_render_or_be_overwritten(self):
        for raw in ('{"retry_block_keywords":null}', '{"retry_blacklist":[1]}', '{"read_roster":"false"}'):
            self.settings.write_text(raw)
            with self.assertRaises(ValueError):
                self.get()
            self.assertEqual(self.settings.read_text(), raw)
        self.settings.write_text('{"ai_api_base_url":null,"ai_api_model":null}')
        view = self.get()
        self.assertTrue(view["warnings"])
        self.assertEqual(view["values"]["ai_api_base_url"], "")
        self.assertEqual(view["values"]["ai_api_model"], "")

    def test_bad_routes_dates_and_corrupt_settings(self):
        for path, args in [("admin", {}), ("stats", {"start": "not-a-date"}), ("stats", {"end": "9999-01-01"}),
                           ("stats-rules", {"rules": {}})]:
            with self.assertRaises(ValueError):
                self.handle(path, args)
        self.settings.write_text("broken")
        with self.assertRaises(ValueError):
            self.get()
        self.assertEqual(self.settings.read_text(), "broken")
