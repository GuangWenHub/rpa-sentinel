"""Synthetic only. No installed extension, credentials, Web UI or service is accessed."""

import json
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from rpa_monitor import config, monitor, storage, terminal_sync, web_connection as conn
from rpa_monitor.plan_browser_bridge import BrowserUnavailable, ReadBridge
from rpa_monitor.plan_timeout import APPLICATION_HISTORY, TASK_HISTORY, SCHEDULE_LIST, UPDATE


START = "2026-01-04 08:00:00"
END = "2026-01-04 08:10:00"


class PatrolConnectionTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(conn, "sleep"))
        self.factory = Mock()
        self.api = self.factory.return_value
        self.reader = self.enterContext(patch.object(conn, "PatrolBridge"))
        self.bridge = self.reader.return_value
        self.bridge.version.return_value = {"version": "1.6.0", "patrol": True}
        self.context = "tab"
        self.jobs = [{"jobUuid": "run", "sceneInstUuid": "task", "jobStatus": "error", "robotUuid": "app",
                      "robotName": "应用", "robotClientName": "bot1", "remark": "执行失败", "secret": "private"}]
        self.tasks = [{"uuid": "task", "createTime": START, "sceneName": "示例任务", "scheduleUuid": "schedule"}]
        self.bridge.exchange.side_effect = self.exchange

    def exchange(self, path, payload, query, stop):
        self.assertIn(path, (TASK_HISTORY, APPLICATION_HISTORY))
        self.assertIsNone(query)
        self.assertFalse(stop.is_set())
        if path == TASK_HISTORY:
            self.assertIs(payload["isLast"], False)
        rows = self.tasks if path == TASK_HISTORY else self.jobs
        return {"context": self.context, "code": "200", "success": True,
                "data": rows, "page": {"total": len(rows)}}

    def test_original_scene_and_job_use_one_scoped_plugin_context(self):
        link = conn.ConnectionStatus()
        self.addCleanup(link.shutdown)
        with conn.patrol_client({"yingdao_connection": "plugin"}, None, link) as reader:
            task, job = reader.scheduled_instance(START, END, "schedule", "task", "run")
        self.assertEqual((task["taskUuid"], job["jobUuid"]), ("task", "run"))
        self.assertEqual(self.bridge.exchange.call_args_list[0].args[1]["scheduleUuidList"], ["schedule"])
        self.assertEqual(self.bridge.exchange.call_count, 2)
        self.assertEqual(link.snapshot()["activeSource"], "")
        self.bridge.close.assert_called_once()
        self.factory.assert_not_called()

    def test_original_scene_rejects_changed_tab_and_unrelated_job(self):
        def switched(path, *args):
            if path == APPLICATION_HISTORY:
                self.context = "different"
            return self.exchange(path, *args)
        self.jobs[0]["sceneInstUuid"] = "later"
        with conn.patrol_client({"yingdao_connection": "plugin"}, None) as reader:
            self.assertIsNone(reader.scheduled_instance(START, END, "schedule", "task", "run"))
        self.bridge.exchange.side_effect = switched
        with conn.patrol_client({"yingdao_connection": "plugin"}, None) as reader:
            with self.assertRaises(RuntimeError):
                reader.scheduled_instance(START, END, "schedule", "task", "run")
        self.factory.assert_not_called()

    def test_plugin_fetches_history_and_reads_a_day_once(self):
        with conn.patrol_client({"yingdao_connection": "plugin"}, self.factory) as client:
            rows = client.list_jobs(START, END)
            self.assertEqual(client.last_list_pages, 2)
            self.assertEqual(rows[0]["taskName"], "示例任务")
            self.assertEqual(rows[0]["triggerTime"], START)
            self.assertEqual(rows[0]["statusCn"], "异常")
            self.assertEqual(rows[0]["robotClientName"], "bot1")
            self.assertNotIn("private", str(rows))
            self.assertEqual(client.query_job("run"), rows[0])
            client.remember([{"jobUuid": "prior", "triggerTime": START}])
            self.jobs.append({**self.jobs[0], "jobUuid": "prior", "jobStatus": "finish"})
            self.assertEqual(client.query_job("prior")["statusCn"], "完成")
            self.assertEqual(client.query_job("prior")["statusCn"], "完成")
            self.assertEqual(self.bridge.exchange.call_count, 4)
            self.assertEqual(terminal_sync._source(client), "console/history")
        self.factory.assert_not_called()
        self.bridge.close.assert_called_once()

    def test_offline_or_opted_out_fallback_uses_api_only_once(self):
        for exc in [OSError(), BrowserUnavailable(), None]:
            self.reader.reset_mock()
            self.factory.reset_mock()
            self.bridge.version.side_effect = exc
            self.bridge.version.return_value = {"version": "1.6.0", "patrol": False}
            self.api.list_jobs.return_value = []
            with conn.patrol_client(config.DEFAULT_SETTINGS, self.factory) as client:
                self.assertEqual(client.list_jobs(START, END), [])
                client.query_job("id")
                client.query_job("other")
                self.assertEqual(client.source, "fallback")
                self.assertEqual(terminal_sync._source(client), "job/query")
            self.reader.assert_called_once()
            self.bridge.close.assert_called_once()
            self.factory.assert_called_once()
            self.api.list_jobs.assert_called_once()
            self.assertEqual(self.api.query_job.call_count, 2)

    def test_status_checks_do_not_steal_the_patrol_port(self):
        link = conn.ConnectionStatus()
        self.addCleanup(link.shutdown)
        started, released = Event(), Event()

        def version(stop):
            started.set()
            if stop.wait(3):
                released.set()
            return {"version": "1.6.0", "patrol": False}

        with patch.object(conn, "plugin_version", side_effect=version) as check:
            self.assertEqual(link.snapshot()["plugin"]["state"], "unknown")
            self.assertTrue(link.snapshot(True)["plugin"]["checking"])
            self.assertTrue(started.wait(1))
            for _ in range(6):
                self.assertTrue(link.snapshot(True)["plugin"]["checking"])
            with conn.patrol_client({"yingdao_connection": "plugin"}, self.factory, link) as client:
                self.assertTrue(released.is_set())
                self.assertEqual(link.snapshot(True)["plugin"]["state"], "unknown")
                with self.assertRaises(ValueError):
                    link.detect()
                self.assertEqual(client.last_read, "")
                client.list_jobs(START, END)
                self.assertEqual(link.snapshot()["activeSource"], "plugin")
                self.assertTrue(link.snapshot()["plugin"]["patrol"])
                client.close()  # The scan can keep running AI after releasing the plugin port.
                self.assertEqual(link.snapshot()["activeSource"], "plugin")
            self.assertEqual(link.snapshot(True)["activeSource"], "")
            check.assert_called_once()

    def test_header_version_is_live_scoped_and_expires(self):
        link = conn.ConnectionStatus()
        self.addCleanup(link.shutdown)
        with patch.object(conn, "monotonic", return_value=100):
            self.assertEqual(link.detect(), {"version": "1.6.0", "patrol": True})
            for _ in range(5):
                self.assertEqual(link.snapshot(True)["plugin"]["state"], "online")
            self.reader.assert_called_once()
        with patch.object(conn, "monotonic", return_value=166):
            self.assertEqual(link.snapshot()["plugin"], {"state": "unknown", "checking": False})
        for exc, state in [(BrowserUnavailable(), "offline"), (OSError("private"), "unavailable")]:
            self.bridge.version.side_effect = exc
            with self.assertRaises(ValueError):
                link.detect()
            observed = link.snapshot()["plugin"]
            self.assertEqual(observed["state"], state)
            self.assertNotIn("private", str(observed))
            self.assertNotIn("version", observed)
        self.bridge.exchange.assert_not_called()
        self.factory.assert_not_called()

    def test_cached_job_lookup_does_not_extend_online_badge(self):
        link = conn.ConnectionStatus()
        with conn.patrol_client({"yingdao_connection": "plugin"}, self.factory, link) as client:
            with patch.object(conn, "monotonic", return_value=100):
                client.list_jobs(START, END)
                self.assertEqual(link.snapshot()["plugin"]["state"], "online")
            with patch.object(conn, "monotonic", return_value=166):
                self.assertEqual(client.query_job("run")["jobUuid"], "run")
                self.assertEqual(link.snapshot()["plugin"]["state"], "unknown")

    def test_patrol_opt_out_and_live_api_are_independent(self):
        link = conn.ConnectionStatus()
        self.bridge.version.return_value = {"version": "1.6.0", "patrol": False}
        self.api.list_jobs.return_value = []
        for mode, expected in [("fallback", "fallback"), ("key", "key")]:
            with conn.patrol_client({"yingdao_connection": mode}, self.factory, link) as client:
                self.assertFalse(client.last_read)
                client.list_jobs(START, END)
                status = link.snapshot()
                self.assertEqual(status["plugin"]["state"], "online")
                self.assertFalse(status["plugin"]["patrol"])
                self.assertEqual(status["activeSource"], expected)
                self.assertEqual(client.last_read, expected)
            self.assertEqual(link.snapshot()["activeSource"], "")
        self.reader.assert_called_once()
        self.api.query_job.side_effect = RuntimeError("failed")
        with conn.patrol_client({"yingdao_connection": "key"}, self.factory, link) as client:
            with self.assertRaises(RuntimeError):
                client.query_job("run")
            self.assertFalse(client.last_read)

    def test_never_fall_back_for_plugin_only_or_malformed_history(self):
        self.bridge.version.return_value = {"version": "1.6.0", "patrol": False}
        with conn.patrol_client({"yingdao_connection": "plugin"}, self.factory) as client:
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, "允许读取"):
                    client.list_jobs(START, END)
        self.reader.assert_called_once()
        self.bridge.version.return_value["patrol"] = True
        self.jobs.append(dict(self.jobs[0]))
        with conn.patrol_client({"yingdao_connection": "fallback"}, self.factory) as client:
            with self.assertRaisesRegex(RuntimeError, "重复"):
                client.list_jobs(START, END)
        self.factory.assert_not_called()

    def test_key_mode_does_not_touch_plugin_or_manual_grant(self):
        with patch.object(monitor, "load_settings", return_value={"yingdao_connection": "key"}), \
                patch.object(monitor, "YingdaoClient", self.factory), \
                patch.object(monitor, "_sync_with_client") as sync:
            monitor._sync_pending(Mock())
            self.assertIsNone(sync.call_args.args[-1])
        self.reader.assert_not_called()

    def test_plugin_fallback_attaches_picture_before_analysis_and_separates_retry(self):
        from rpa_monitor.web_records import WebRecords
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.multiple(storage, DATA_DIR=root, ensure_layout=lambda: None))
        self.enterContext(patch.object(monitor, "housekeeping"))
        self.enterContext(patch.object(monitor, "YingdaoClient", self.factory))
        self.enterContext(patch.object(monitor, "load_settings", return_value={"yingdao_connection": "fallback"}))
        self.enterContext(patch.object(terminal_sync, "load_settings", return_value={"loop_task_names": []}))
        analyze = self.enterContext(patch.object(monitor, "analyze", return_value={"summary": "original"}))
        self.tasks[0]["createTime"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.jobs[0].pop("remark")
        self.jobs[0].update(robotClientUuid="machine", startTime=START, endTime=END)
        def download(url, key):
            dest = root / "screenshots" / (key + ".png")
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes(b"\x89PNG\r\n\x1a\n" + url.encode())
            return str(dest)
        def lookup(uid):
            return {"jobUuid": uid, "status": "error", "robotUuid": "app", "robotClientUuid": "machine",
                    "remark": "第一次报错" if self.jobs[0]["endTime"] == END else "重试报错",
                    "startTime": START, "endTime": self.jobs[0]["endTime"], "screenshotUrl": "test://" + self.jobs[0]["endTime"]}
        self.api.download_screenshot.side_effect = download
        self.api.query_job.side_effect = lookup
        self.assertEqual(monitor.run_scan(force=True, analyze_ai=True)["connectionSource"], "plugin")
        self.assertEqual(analyze.call_args.args[0]["remark"], "第一次报错")
        self.assertEqual(analyze.call_args.args[1], str(root / "screenshots" / "run.png"))
        records = WebRecords()
        original = records.handle("screenshot", {"id": "run"})["image"]
        self.jobs[0]["endTime"] = "2026-01-04 08:20:00"
        for _ in range(2):
            self.assertEqual(monitor.sync_pending()["connectionSource"], "plugin")
        events = records.handle("timeline", {"id": "run"})["events"]
        self.assertEqual(len(events), 2)
        self.assertEqual([e.get("summary") for e in events], ["第一次报错", "重试报错"])
        self.assertEqual(storage.read_ndjson("anomalies.ndjson")[0]["job"]["remark"], "第一次报错")
        self.assertEqual(storage.read_json("run_records.json", [])[0]["remark"], "重试报错")
        self.assertEqual(events[0]["picture"], "original")
        self.assertNotEqual(records.handle("screenshot", {"id": "run", "picture": events[1]["picture"]})["image"], original)
        self.assertEqual(records.handle("screenshot", {"id": "run"})["image"], original)
        self.assertEqual(self.api.query_job.call_count, 2)
        self.assertEqual(self.api.download_screenshot.call_count, 2)
        self.assertNotIn("test://", str(storage.read_json("run_records.json", [])) + str(storage.read_ndjson("anomalies.ndjson")))
        analyze.assert_called_once()
        self.api.retry_job.assert_not_called()

    def test_patrol_scan_through_monitor_with_only_temporary_records(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.enterContext(patch.multiple(storage, DATA_DIR=root, ensure_layout=lambda: None))
        self.enterContext(patch.object(monitor, "housekeeping"))
        self.enterContext(patch.object(monitor, "YingdaoClient", self.factory))
        self.enterContext(patch.object(monitor, "load_settings", return_value={"yingdao_connection":"plugin"}))
        self.enterContext(patch.object(terminal_sync, "load_settings", return_value={"loop_task_names":[]}))
        self.tasks[0]["createTime"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        result = monitor.run_scan(force=True, analyze_ai=False)
        self.assertEqual(result["connectionSource"], "plugin")
        self.assertEqual(result["fetched"], 1)
        self.assertEqual(storage.read_ndjson("anomalies.ndjson")[0]["job"]["jobUuid"], "run")
        self.jobs[0]["jobStatus"] = "finish"
        self.assertEqual(monitor.sync_pending()["recoverySync"]["resolved"], 1)
        self.assertTrue(storage.read_ndjson("anomalies.ndjson")[0]["resolved"])
        self.factory.assert_not_called()


class SignedPatrolTests(TestCase):
    def test_version_challenge_is_signed_but_no_plan_or_write_path_accepted(self):
        bridge = conn.PatrolBridge.__new__(conn.PatrolBridge)
        signer = Mock()
        signer.sign.return_value = "signature"
        ReadBridge.__init__(bridge, port=0, identity=signer)
        self.addCleanup(bridge.close)
        stop = Event()
        for path in (SCHEDULE_LIST, UPDATE, "/anything"):
            with self.assertRaises(PermissionError):
                bridge.exchange(path, None, None, stop)
        with ThreadPoolExecutor(1) as worker:
            pending = worker.submit(bridge.version, stop)
            code, envelope = bridge.read_message("/read-next", {"challenge": "a" * 36})
            self.assertEqual(code, 200)
            signer.sign.assert_called_once_with(envelope["message"])
            content = json.loads(envelope["message"])
            self.assertEqual((content["channel"], content["path"]), ("patrol", "sentinel.version"))
            reply = {**content, "result":{"code":"200","version":"1.6.0","patrol":True,"extra":"not-output"}}
            self.assertEqual(bridge.read_message("/read-result", reply)[0], 200)
            self.assertEqual(pending.result(timeout=2), {"version":"1.6.0","patrol":True})

    def test_isolated_plugin_version_and_projection(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node required")
        run = subprocess.run([node, str(Path(__file__).with_name("browser_patrol.cjs"))], capture_output=True,
                             timeout=15, encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("PASS", run.stdout)
