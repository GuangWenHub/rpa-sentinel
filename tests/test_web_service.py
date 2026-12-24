"""Production local host contract. No real scans, notifications or desktop operations."""
from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, call, patch

from rpa_monitor import config, storage, timeout_cache, web_service


class ServiceTests(unittest.TestCase):
    def setUp(self):
        location = TemporaryDirectory()
        self.addCleanup(location.cleanup)
        self.root = Path(location.name)
        self.settings_file = self.root / "settings.json"
        self.stamp = datetime(2026, 12, 18, 7, 59)
        for guard in (
            patch.object(config, "SETTINGS_FILE", self.settings_file),
            patch.object(config, "DATA_DIR", self.root),
            patch.object(storage, "DATA_DIR", self.root),
            patch.object(storage, "ensure_layout"),
            patch.object(config, "ensure_layout"),
            patch.object(config, "codex_models", return_value=[]),
            patch.object(config, "env", return_value="private"),
            patch.object(timeout_cache, "scope", return_value="fake-session"),
            patch.object(web_service, "datetime"),
            patch.object(web_service, "_rss", return_value=35.25),
            patch.object(web_service.monitor, "run_scan"),
            patch.object(web_service.monitor, "sync_pending"),
            patch.object(web_service, "ignore_loop_anomalies"),
            patch.object(storage, "record_diagnostic", return_value="test123"),
        ):
            guard.start()
            self.addCleanup(guard.stop)
        web_service.datetime.now.side_effect = lambda: self.stamp
        self.records, self.settings, self.actions = Mock(), Mock(), Mock()
        self.alert, self.restart = Mock(return_value=[]), Mock()
        self.service = self.host()
        self.scan = web_service.monitor.run_scan
        self.sync = web_service.monitor.sync_pending

    def host(self):
        return web_service.Service(self.records, self.settings, self.actions,
                                   self.alert, self.restart)

    def one_cycle(self, function):
        """Make one pass over the scheduler without sleeping."""
        stop = self.service.closing
        event = self.service.wake if function == self.service.patrol else stop
        with patch.object(event, "wait", side_effect=lambda *_: stop.set()):
            function()
        stop.clear()

    def test_status_pause_resume_and_reopen_preserve_unrelated_settings(self):
        storage.write_json("settings.json", {"manual_option": "private", "web_start_page": "机器人状态"})
        storage.write_json("monitor_state.json", {"lastScanAt": "2026-12-17 17:20:00", "raw": "private"})
        status = self.service.handle("status", {})
        self.assertTrue(status["configured"])
        self.assertTrue(status["roster"])
        self.assertEqual(status["memory"], 35.25)
        self.assertEqual((status["landing"], status["frequency"]), ("机器人状态", 10))
        self.assertEqual((status["next"], status["last"]), ("2026-12-18 08:00", "2026-12-17 17:20:00"))
        self.assertNotIn("private", str(status))
        for invalid in ("true", 1, [], None):
            with self.assertRaises(ValueError):
                self.service.handle("pause", {"paused": invalid})
        paused = self.service.handle("pause", {"paused": True})
        self.assertEqual(paused["next"], "")
        self.assertTrue(self.host().status()["paused"])
        self.assertEqual(json.loads(self.settings_file.read_text(encoding="utf-8"))["manual_option"], "private")
        self.stamp = datetime(2026, 12, 18, 8, 1)
        self.one_cycle(self.service.patrol)
        self.scan.assert_not_called()
        self.assertEqual(self.service.handle("pause", {"paused": False})["next"], "2026-12-18 08:10")

    def test_resource_windows_use_raw_samples_and_keep_gaps(self):
        store = web_service.resources
        scope = self.service.views.scope
        end = 1800000000
        with patch.object(store.time, "time", return_value=end):
            def query(hours):
                return self.service.handle("resource-history", {"hours": hours})
            for hours in (True, "1", None, 23):
                with self.assertRaises(ValueError):
                    query(hours)
            self.assertFalse(query(1)["memory"]["count"])
            for age, cpu, rss in [(604801, None, 500), (90000, 4, 125), (3650, 7, 110),
                                  (600, None, 10), (75, 6, 90), (45, 0, 20), (15, 0, None)]:
                store.record(scope, end-age, cpu, rss)
            store.record("different", end-1, 100, 800)
            data = query(1)
            self.assertEqual([data["memory"][k] for k in ("peak", "average", "count", "peakAt")],
                             [90, 40, 3, end-75])
            self.assertEqual(data["cpu"]["average"], 2)
            self.assertEqual(query(6)["memory"]["peak"], 110)
            self.assertEqual(query(24)["memory"]["average"], 57.5)
            self.assertEqual(query(168)["memory"]["peak"], 125)
            self.assertEqual(len(query(168)["cpu"]["points"]), 3)
            self.assertEqual(query(168)["cpu"]["points"][-1]["average"], 2)
            self.assertEqual(self.host().handle("resource-history", {"hours": 1}), data)
            with store._database(1) as db:
                self.assertEqual(db.execute("SELECT min(stamp) FROM resource_samples").fetchone()[0], end-90000)
            self.service.handle("ui-pref", {"name": "resourceHours", "value": 24})
            self.assertEqual(self.host().handle("bootstrap", {})["prefs"]["resourceHours"], 24)

    def test_resource_tick_while_paused_and_after_sleep(self):
        self.service.handle("pause", {"paused": True})
        store = web_service.resources
        sampler = self.service.resources
        with patch.object(store, "time") as clk, patch.object(store.os, "cpu_count", return_value=4), \
                patch.object(store, "record") as writer:
            def cycle(t):
                clk.monotonic.return_value = t
                clk.process_time.return_value = t/5
                clk.time.return_value = 1800000000+t
                self.one_cycle(self.service.patrol)
            cycle(0)
            self.assertEqual(writer.call_args.args[-2:], (None, 35.25))
            cycle(29)
            self.assertEqual(writer.call_count, 1)
            cycle(30)
            self.assertEqual(writer.call_args.args[-2:], (5, 35.25))
            cycle(300)
            self.assertIsNone(writer.call_args.args[-2])
            writer.side_effect = OSError("private")
            cycle(330)
            self.assertIn("失败", sampler.problem)
            self.assertNotIn("private", sampler.problem)
            self.assertFalse(self.service.problem)
            writer.side_effect = None
            cycle(360)
            self.assertFalse(sampler.problem)
            self.assertEqual(sampler.stamp, 1800000360)
            clk.process_time.side_effect = OSError("private")
            cycle(390)
            self.assertIn("计数器", sampler.problem)
            self.assertFalse(self.service.problem)
        self.scan.assert_not_called()

    def test_invalid_settings_never_enable_a_default_scan(self):
        for bad in ('{', '[]', '{"paused":"false"}', '{"start_time":"invalid"}'):
            self.settings_file.write_text(bad, encoding="utf-8")
            self.service.reload()
            state = self.service.status()
            self.assertTrue(state["paused"])
            self.assertIn("settings.json", state["problem"])
            self.assertIsNone(self.service.due)
            with self.assertRaises(ValueError):
                self.service.start("scan")
            self.assertEqual(self.settings_file.read_text(), bad)
        self.scan.assert_not_called()
        storage.write_json("settings.json", {"paused": False})
        self.assertTrue(self.service.status()["next"])

    def test_paused_manual_scan_still_forces_once_without_enabling_patrol(self):
        self.service.handle("pause", {"paused": True})
        entered, release = threading.Event(), threading.Event()
        notices = [{"type": "new_error", "jobUuid": "test-only"}]

        self.alert.return_value = [{"id": "test-only", "name": "模拟任务", "text": "超时",
                                    "at": "2026-12-18T08:00:00"}]

        def work(*, force, link):
            entered.set()
            release.wait(3)
            return {"ok": True, "fetched": 12, "notifications": notices}

        self.scan.side_effect = work
        # Keep the worker handle for deterministic cleanup even on failure.
        threads = []
        actual = threading.Thread

        def launch(*args, **kwargs):
            threads.append(actual(*args, **kwargs))
            return threads[-1]

        with patch.object(web_service.threading, "Thread", side_effect=launch):
            try:
                self.assertTrue(self.service.handle("scan", {})["started"])
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.service.status()["job"], "scan")
                for route in ("sync", "scan", "restart"):
                    with self.assertRaises(ValueError):
                        self.service.handle(route, {"confirm": True})
            finally:
                release.set()
                for worker in threads:
                    worker.join(3)
        self.assertFalse(threads[0].is_alive())
        self.scan.assert_called_once_with(force=True, link=self.service.link)
        self.sync.assert_not_called()
        self.restart.assert_not_called()
        self.alert.assert_called_once_with(notices)
        result = self.service.status()
        self.assertEqual((result["job"], result["next"], result["serial"]), ("", "", 1))
        self.assertIn("12", result["message"])
        self.assertEqual(result["problem"], "")
        self.assertEqual(result["events"], self.alert.return_value)

    def test_automatic_scan_honors_roster_and_recomputes_next_slot(self):
        self.scan.return_value = {"ok": True, "skipped": "off", "message": "当天未排班，已跳过"}
        with patch.object(self.service, "start", side_effect=self.service._work) as start:
            self.one_cycle(self.service.patrol)
            start.assert_not_called()
            self.stamp = datetime(2026, 12, 18, 8, 0)
            self.one_cycle(self.service.patrol)
            self.one_cycle(self.service.patrol)
            start.assert_called_once_with("scheduled")
        self.scan.assert_called_once_with(force=False, link=self.service.link)
        self.assertIn("未排班", self.service.message)
        self.assertEqual(self.service.status()["next"], "2026-12-18 08:10")
        self.alert.assert_not_called()
        self.scan.return_value = {"ok": False, "skipped": "no_roster"}
        self.service._work("scheduled")
        self.assertIn("排班", self.service.problem)
        self.assertEqual(self.service.serial, 2)
        self.stamp = datetime(2026, 12, 18, 17, 30)
        self.service.reload()
        self.assertEqual(self.service.status()["next"], "2026-12-19 08:00")

    def test_connection_source_survives_restart_but_heartbeat_and_skips_do_not_replace_it(self):
        self.scan.return_value = {"ok": True, "connectionSource": "fallback"}
        self.service._work("scheduled")
        status = self.service.status()
        self.assertEqual(status["lastSource"], "fallback")
        self.assertGreater(status["lastSourceAt"], 0)
        for result in ({"ok": True, "skipped": "off", "connectionSource": "key"},
                       {"ok": False, "connectionSource": "plugin"}, {"ok": True, "connectionSource": ""}):
            self.sync.return_value = result
            self.service._work("sync")
            self.assertEqual(self.service.status()["lastSource"], "fallback")
        with patch.object(self.service.link, "snapshot", return_value={}) as snapshot:
            self.service.handle("status", {"checkPlugin": True})
            snapshot.assert_called_once_with(True)
        restored = self.host().status()
        self.assertEqual(restored["lastSourceAt"], status["lastSourceAt"])
        self.assertEqual(restored["plugin"]["state"], "unknown")
        config.env.return_value = "other-profile"
        self.assertEqual(self.host().status()["lastSource"], "")

    def test_save_settings_recomputes_immediately_and_external_changes_reload(self):
        self.stamp = datetime(2026, 12, 18, 8, 4)
        new = {"frequency_minutes": 7, "start_time": "08:02", "read_roster": False}
        self.settings.handle.side_effect = lambda route, body: storage.write_json("settings.json", new)
        self.service.handle("save-settings", {"values": new})
        self.assertEqual(self.service.due, datetime(2026, 12, 18, 8, 9))
        self.assertFalse(self.service.status()["roster"])
        self.settings_file.unlink()
        self.assertEqual(self.service.status()["next"], "2026-12-18 08:10")

    def test_failures_are_isolated_and_sync_does_not_run_scan(self):
        self.scan.side_effect = OSError("private")
        self.service._work("scan")
        self.assertIn("test123", self.service.problem)
        self.assertNotIn("private", str(self.service.status()))
        self.assertEqual(self.service.job, "")
        self.alert.assert_not_called()
        self.sync.return_value = {"ok": True, "recoverySync": {"resolved": 7}, "terminalSync": {"ok": False}}
        self.service._work("sync")
        self.assertIn("7", self.service.message)
        self.assertIn("终态", self.service.problem)
        self.scan.assert_called_once_with(force=True, link=self.service.link)
        self.sync.assert_called_once_with(console=None, link=self.service.link)
        self.sync.return_value = {"ok": True, "skipped": "execution_sync_busy"}
        self.service._work("sync")
        self.assertIn("未执行", self.service.problem)
        self.sync.return_value = {"ok": True, "recoverySync": {"resolved": 3}}
        self.service._work("sync")
        self.assertEqual((self.service.problem, self.service.serial), ("", 4))

    def test_background_action_errors_do_not_terminate_queue_or_expose_details(self):
        self.actions.tick.side_effect = [OSError("private"), OSError("private"), None]
        for _ in range(2):
            self.one_cycle(self.service.dispatch)
            self.assertIn("test123", self.service.status()["actionProblem"])
            self.assertNotIn("private", str(self.service.status()))
        storage.record_diagnostic.assert_called_once()
        self.one_cycle(self.service.dispatch)
        self.assertEqual(self.service.status()["actionProblem"], "")
        self.assertEqual(self.actions.tick.call_count, 3)

    def test_plans_are_scoped_projection_only(self):
        timeout_cache.save_review({"private": {"name": "日报", "enabled": True, "basis": "private", "fields": [
            {"name": "最大等待", "current": {"enabled": False, "minutes": 90},
             "suggestion": {"value": 30, "samples": [{"raw": "private"}], "reason": "推荐"},
             "ai_value": 35, "ai_note": "超时 token=private", "source": "手填", "text": "45"},
            {"name": "运行", "current": {"enabled": True, "minutes": 55}, "suggestion": None},
            {"name": "需核对", "current": None, "note": "样本不足"},
        ]}})
        original = (self.root / timeout_cache.REVIEW).read_bytes()
        result = self.service.handle("plans", {})
        self.assertIn("groups", result)
        self.assertFalse(result["connected"])
        self.assertFalse(result["writable"])
        self.assertNotIn("private", str(result))
        self.assertEqual((self.root / timeout_cache.REVIEW).read_bytes(), original)
        timeout_cache.scope.return_value = "another-session"
        self.assertEqual(self.host().handle("plans", {})["groups"], [])

    def test_batch_cannot_continue_across_connection_changes(self):
        epoch = self.service.views.epoch
        for route in ("batch-mark", "action", "schedule", "analyze"):
            result = self.service.handle(route, {"batchEpoch": epoch + 1})
            self.assertEqual(result["state"], "blocked")
        self.actions.handle.assert_not_called()
        self.records.handle.assert_not_called()
        body = {"batchEpoch": epoch, "confirmed": True}
        self.service.handle("batch-mark", body)
        self.records.handle.assert_called_once_with("batch-mark", body)
        self.records.handle.side_effect = web_service.SelectionChanged("private")
        result = self.service.handle("batch-mark", body)
        self.assertEqual(result["state"], "blocked")
        self.assertIn("本批未写入", result["message"])

    def test_routes_are_fixed_and_sensitive_operations_require_explicit_choices(self):
        for key, delegate in (("records", self.records), ("settings", self.settings), ("schedule", self.actions)):
            params = {"example": True}
            self.service.handle(key, params)
            delegate.handle.assert_called_once_with(key, params)
        for key, params in (("shell", {}), ("desktop", {"key": "../plans"}), ("restart", {"confirm": 1}),
                            ("restart", {}), ("ignore-loops", {}), ("plan-write", {})):
            with self.assertRaises(ValueError):
                self.service.handle(key, params)
        self.restart.assert_not_called()
        web_service.ignore_loop_anomalies.assert_not_called()
        with self.assertRaises(ValueError):
            self.service.handle("desktop", {"key": "plans"})
        self.service.handle("preview-loops", {})
        self.service.handle("ignore-loops", {"revision": "v"})
        self.assertEqual(web_service.ignore_loop_anomalies.call_args_list, [call(), call("v")])
        self.service.handle("restart", {"confirm": True})
        self.restart.assert_called_once_with()
        self.service.closing.set()
        with self.assertRaises(ValueError):
            self.service.handle("status", {})

    def test_unsuccessful_response_never_reports_success(self):
        for mode, handler in (("scan", self.scan), ("sync", self.sync)):
            handler.return_value = {"ok": False, "message": "private", "fetched": 999}
            self.service._work(mode)
            status = self.service.status()
            self.assertTrue(status["problem"])
            self.assertNotIn("private", str(status))
            self.assertNotIn("巡检完成", status["message"])
            self.assertNotIn("同步完成", status["message"])
        self.alert.assert_not_called()

    def test_notification_failure_does_not_discard_scan_result(self):
        self.alert.side_effect = OSError("private")
        self.scan.return_value = {"ok": True, "fetched": 7, "notifications": [{"type": "new_error"}]}
        self.service._work("scheduled")
        self.assertIn("巡检完成", self.service.message)
        self.assertIn("7", self.service.message)
        self.assertIn("通知发送失败", self.service.problem)
        self.assertNotIn("private", str(self.service.status()))
        self.assertEqual(self.service.serial, 1)
        self.scan.return_value = {"ok": True, "fetched": 2}
        self.service._work("scheduled")
        self.assertEqual(self.service.problem, "")

    def test_plans_never_expose_malformed_numeric_payloads_or_credentials(self):
        private = {"token": "private"}
        timeout_cache.save_review({"id": {"name": "日报", "enabled": True, "fields": [
            {"name": "最大等待", "current": {"enabled": True, "minutes": private},
             "suggestion": {"value": private, "samples": []}, "ai_value": private,
             "ai_note": '{"token":"private"}', "source": "Cookie: private", "text": "45"},
        ]}})
        try:
            projected = self.service.handle("plans", {})
        except ValueError as exc:
            self.assertNotIn("private", str(exc))
        else:
            self.assertNotIn("private", str(projected))

    def test_cache_and_preferences_survive_without_browser_state(self):
        self.service.handle("ui-pref", {"name": "runColumns", "value": ["1", "3"]})
        self.service.handle("ui-pref", {"name": "scope", "value": {"excludeLoop": True, "excludeAdvanced": False}})
        self.records.handle.return_value = {"rows": [{"name": "测试记录"}]}
        self.service.handle("records", {"view": "runs", "offset": 0, "limit": 100})
        self.service.handle("records", {"view": "runs", "q": "do not store"})
        self.service.views.events([{"name":"测试提醒","at":"2026-12-18T08:00:00"}])
        reopened = self.host()
        result = reopened.handle("status", {"includeViews": True})
        self.assertEqual(result["events"][0]["name"], "测试提醒")
        self.assertNotIn("local", reopened.status())
        local = result["local"]
        self.assertEqual(local["prefs"]["runColumns"], ["1","3"])
        self.assertEqual(len(local["views"]), 1)
        self.assertNotIn("do not store", str(local))
        self.assertNotIn("private", str(local))
        with self.assertRaises(ValueError):
            reopened.handle("ui-pref", {"name":"accessKey","value":"private"})
        with self.assertRaises(ValueError):
            reopened.handle("cache-clear", {"groups":["history"],"confirm":True})
        def preview():
            return reopened.handle("cache-preview", {"groups":["pages"]})["groups"]
        request = {"groups":["pages"],"confirm":True,"preview":preview()}
        reopened.views.remember("robots", {}, {"robots":[]}, 0)
        with self.assertRaises(ValueError):
            reopened.handle("cache-clear", request)
        request["preview"] = preview()
        changed = reopened.handle("cache-clear", request)
        self.assertEqual(changed["cleared"],2)
        reopened.views.remember("robots", {}, {"robots":[]}, 0)
        after = self.host().handle("status", {"includeViews": True})
        self.assertEqual(after["local"]["views"], [])
        self.assertEqual(after["local"]["prefs"], local["prefs"])
        self.assertEqual(after["events"], result["events"])

    def test_restart_blocked_for_ongoing_plan_writes(self):
        self.service.plans.writing = True
        with self.assertRaises(ValueError):
            self.service.handle("restart", {"confirm":True})
        self.restart.assert_not_called()

    def test_queue_does_not_signal_another_scan(self):
        self.scan.return_value = {"ok": True, "fetched": 3}
        self.service._work("scheduled")
        before = self.service.status()
        self.actions.tick.return_value = ["waiting"]
        self.one_cycle(self.service.dispatch)
        after = self.service.status()
        self.assertEqual(before["scanSerial"], 1)
        self.assertEqual(after["scanSerial"], before["scanSerial"])
        self.assertGreater(after["serial"], before["serial"])

    def test_key_only_stops_plan_connection_before_returning(self):
        page = self.service.plans
        page.cache.set("example", None)
        page.retry_at = 100
        page.waiting_step = "plans"
        page.preview = {"token": "example"}
        self.settings.handle.return_value = {"values": {"yingdao_connection": "key"}}
        self.service.handle("save-settings", {})
        self.assertFalse(page.read_token() or page.retry_at or page.waiting_step or page.preview)

    def test_save_old_account_before_key_replacement(self):
        page = self.service.plans
        page.save_due = 7
        with patch.object(page, "persist_review", return_value=False):
            with self.assertRaisesRegex(ValueError, "草稿保存失败"):
                self.service.handle("save-settings", {})
        self.settings.handle.assert_not_called()

    def test_account_change_does_not_reuse_snapshots(self):
        self.service.views.remember("overview", {}, {"rows":[{"name":"old"}]}, 0)
        config.env.return_value = "different"
        self.service.handle("save-settings", {})
        self.assertEqual(self.service.handle("bootstrap", {})["views"], [])

    def test_previous_draft_is_preserved_before_replace_and_unknown_format_is_protected(self):
        import json, sqlite3, zlib
        from contextlib import closing
        timeout_cache.save_review({"a":{"fields":[{"text":"36","checked":True}]}})
        timeout_cache.save_review({"a":{"fields":[{"text":"42","checked":False}]}})
        with closing(sqlite3.connect(self.root / "plan_timeout_revisions.sqlite3")) as db:
            raw = db.execute("SELECT body FROM revisions WHERE scope=?",("fake-session",)).fetchone()[0]
            draft = json.loads(zlib.decompress(raw))
            self.assertEqual(draft["plans"]["a"]["fields"][0], {"text":"36","checked":True})
        path = self.root / timeout_cache.REVIEW
        path.write_text("{",encoding="utf-8")
        with self.assertRaises(ValueError):
            timeout_cache.save_review({"b":{}})
        self.assertEqual(path.read_text(),"{")
