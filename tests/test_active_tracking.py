import copy
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from rpa_monitor import monitor, storage


NOW = datetime(2026, 10, 19, 9, 0, tzinfo=timezone(timedelta(hours=8)))


class FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz is None else NOW.astimezone(tz)


def job(uid="old-run", status="running"):
    return {"jobUuid": uid, "taskName": "07:30每日_库存统计", "robotName": "库存应用",
            "robotUuid": "app", "triggerTime": "2026-10-18 07:30:03",
            "startTime": "2026-10-18 07:30:30", "status": status}


class ActiveTrackingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.client = Mock()
        self.client.list_jobs.return_value = []
        self.client.query_job.side_effect = AssertionError("unexpected query")
        for patcher in (patch.object(storage, "DATA_DIR", Path(self.directory.name)),
                        patch.object(storage, "ensure_layout"), patch.object(monitor, "housekeeping"),
                        patch.object(monitor, "datetime", FixedDateTime),
                        patch.object(monitor, "load_settings", return_value={}),
                        patch.object(monitor, "YingdaoClient", return_value=self.client)):
            patcher.start()
            self.addCleanup(patcher.stop)
        storage.write_json("monitor_state.json", {"completedThrough": (NOW - timedelta(minutes=10)).isoformat()})

    def store_image(self, url, uid):
        folder = Path(self.directory.name) / "screenshots"
        folder.mkdir(exist_ok=True)
        path = folder / (uid + ".png")
        path.write_bytes(b"\x89PNG\r\n\x1a\nsynthetic")
        return str(path)

    def scan(self):
        return monitor.run_scan(force=True, analyze_ai=False)

    def test_repeated_failures_record_each_end_without_renotifying(self):
        from rpa_monitor.web_records import WebRecords
        first = {**job(status="error"), "remark": "第一份报错", "endTime": "2026-10-18 07:54:00"}
        second = {**first, "remark": "第二份报错", "endTime": "2026-10-18 09:00:00"}
        self.client.list_jobs.return_value = [first]
        self.client.query_job.side_effect = [first, second, second, job(status="finish")]
        self.assertEqual(len(self.scan()["notifications"]), 1)
        self.client.list_jobs.return_value = []
        for _ in range(3):
            self.assertEqual(self.scan()["notifications"], [])
        row, = storage.read_ndjson("anomalies.ndjson")
        self.assertTrue(row["resolved"])
        self.assertEqual(row["job"]["remark"], "第一份报错")
        trace = WebRecords().handle("timeline", {"id": "old-run"})
        self.assertEqual([x["summary"] for x in trace["events"]], ["第一份报错", "第二份报错"])
        self.client.retry_job.assert_not_called()

    def test_tracked_retry_screenshot_only_uses_fresh_detail(self):
        first = {**job(status="error"), "remark": "第一次", "endTime": "2026-10-18 07:54:00",
                 "screenshotUrl": "test://first"}
        second = {**job(status="error"), "remark": "第二次", "endTime": "2026-10-18 09:00:00",
                  "screenshotUrl": "test://next"}
        third = {**job(status="error"), "endTime": "2026-10-18 09:30:00"}
        self.client.list_jobs.return_value = [first]
        self.client.query_job.side_effect = [first, job(), second, job(), third]
        self.client.download_screenshot.return_value = "example.png"
        self.scan()
        self.client.list_jobs.return_value = []
        for _ in range(4):
            self.scan()
        calls = self.client.download_screenshot.call_args_list
        self.assertEqual([c.args[0] for c in calls], ["test://first", "test://next"])
        self.assertNotEqual(calls[0].args[1], calls[1].args[1])
        row, = storage.read_json("run_records.json", [])
        self.assertEqual(len(row["failureEvents"]), 3)
        self.assertNotIn("image", row["failureEvents"][-1])

    def test_missing_first_picture_is_backfilled_once_on_manual_sync(self):
        first = {**job(status="error"), "endTime": "2026-10-18 07:45:00"}
        self.client.list_jobs.return_value = [first]
        self.client.query_job.side_effect = [first, dict(first, screenshotUrl="test://late"),
                                             dict(first, screenshotUrl="test://renewed")]
        self.scan()
        record, = storage.read_ndjson("anomalies.ndjson")
        record.update(aiState="done", analysis={"summary": "first decision"})
        storage.write_ndjson("anomalies.ndjson", [record])
        self.client.download_screenshot.side_effect = self.store_image
        with patch.object(monitor, "analyze") as analyze:
            for _ in range(2):
                self.assertTrue(monitor.sync_pending()["ok"])
            analyze.assert_not_called()
        self.client.download_screenshot.assert_called_once_with("test://late", "old-run")
        updated, = storage.read_ndjson("anomalies.ndjson")
        self.assertEqual(updated["job"]["screenshotPath"], "data/screenshots/old-run.png")
        self.assertEqual(updated["analysis"], record["analysis"])
        self.assertEqual(updated["handlingStatus"], "pending")
        self.assertNotIn("test://", str(storage.read_json("run_records.json", [])) + str(updated))
        self.client.retry_job.assert_not_called()

    def test_plugin_image_lookup_uses_only_verified_fallback_and_respects_cooldown(self):
        first = dict(job(status="error"), robotClientUuid="machine", endTime="2026-10-18 07:45:00")
        record = {"job": dict(first)}
        client = Mock(source="plugin", mode="plugin")
        api = client.api_factory.return_value
        def supplement(**options):
            monitor._supplement_evidence(client, [record], [first.copy()], [first], **options)
        supplement()
        client.api_factory.assert_not_called()
        client.mode = "fallback"
        api.query_job.side_effect = TimeoutError("private link")
        supplement()
        supplement()
        api.query_job.assert_called_once_with("old-run")
        self.assertNotIn("private link", str(record))
        api.query_job.side_effect = None
        valid = dict(first, screenshotUrl="test://image", remark="sample issue")
        for changes in ({"jobUuid": "different"}, {"status": "finish"}, {"robotUuid": "other"},
                        {"startTime": None}, {"endTime": "2026-10-18 07:45:01"}, {"robotClientUuid": "wrong"}):
            api.query_job.return_value = {**valid, **changes}
            supplement(manual=True)
        api.download_screenshot.assert_not_called()
        api.query_job.return_value = valid
        api.download_screenshot.side_effect = self.store_image
        supplement(manual=True)
        supplement(manual=True)
        api.download_screenshot.assert_called_once_with("test://image", "old-run")
        self.assertEqual(record, {"job": dict(first, screenshotPath="data/screenshots/old-run.png", remark="sample issue")})
        client.query_job.assert_not_called()

    def test_supplement_ignores_handled_issues_and_limits_extra_requests(self):
        rows = [dict(job(str(i), "error"), endTime="2026-10-18 07:45:00") for i in range(16)]
        records = [{"job": dict(row)} for row in rows]
        records[0]["resolved"] = True
        records[1]["handlingStatus"] = "ignored"
        records[2]["job"]["executionIssue"] = "subtask_not_executed"
        client = Mock(source="plugin", mode="fallback")
        api = client.api_factory.return_value
        api.query_job.side_effect = lambda uid: rows[int(uid)]
        monitor._supplement_evidence(client, records, rows, rows, known={str(i) for i in range(15)})
        calls = [call.args[0] for call in api.query_job.call_args_list]
        self.assertEqual(len(calls), 10)
        self.assertEqual(calls[0], "15")
        self.assertFalse({"0", "1", "2"}.intersection(calls))
        api.download_screenshot.assert_not_called()

        api.query_job.reset_mock()
        monitor._supplement_evidence(client, records, rows, rows, manual=True)
        self.assertEqual({c.args[0] for c in api.query_job.call_args_list[:3]}, {"12", "13", "14"})

    def test_list_image_survives_missing_link_in_same_detail_but_not_changed_attempt(self):
        first = dict(job(status="error"), endTime="2026-10-18 07:45:00")
        record = {"job": first.copy()}
        row = dict(first, screenshotPath="old-run.png")
        client = Mock(source="key")
        client.download_screenshot.return_value = "local-image"
        latest = dict(first, endTime="2026-10-18 07:50:00")
        signed = dict(first, screenshotUrl="test://only-list")
        monitor._supplement_evidence(client, [record], [row], [signed, latest])
        client.download_screenshot.assert_not_called()
        monitor._supplement_evidence(client, [record], [row], [signed, first])
        client.download_screenshot.assert_called_once_with("test://only-list", "old-run")
        self.assertEqual(record["job"]["screenshotPath"], "local-image")

    def test_signed_download_rejects_redirect_bad_image_oversize_and_unsafe_paths(self):
        from rpa_monitor import yingdao
        folder = Path(self.directory.name) / "screenshots"
        folder.mkdir()
        client = object.__new__(yingdao.YingdaoClient)
        url = "https://sample.oss-cn-hangzhou.aliyuncs.com/asset?demo=private"
        with patch.object(yingdao, "SCREENSHOT_DIR", folder), patch.object(yingdao, "urlopen") as fetch:
            for link, uid in (("https://example.invalid/asset", "run"), (url, "../other"),
                              (url.replace("https:", "http:"), "run"), (url.replace("sample.", "user@sample."), "run")):
                with self.assertRaises(ValueError):
                    client.download_screenshot(link, uid)
            fetch.assert_not_called()
            response = fetch.return_value.__enter__.return_value
            response.getcode.return_value = 200
            raw = b"\x89PNG\r\n\x1a\ndemoIEND\xaeB\x60\x82"
            response.read.return_value = raw
            path = Path(client.download_screenshot(url, "run"))
            self.assertEqual(path.read_bytes(), raw)
            response.read.assert_called_once_with(yingdao.MAX_IMAGE_BYTES + 1)
            self.assertFalse(fetch.call_args.args[0].has_header("Authorization"))
            for code, payload in ((302, raw), (200, b"<html>"), (200, raw[:-1]),
                                  (200, raw + b"x" * yingdao.MAX_IMAGE_BYTES + raw)):
                response.getcode.return_value = code
                response.read.return_value = payload
                with self.assertRaises(ValueError) as error:
                    client.download_screenshot(url, "run")
                self.assertNotIn("private", str(error.exception))
                self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(list(folder.iterdir()), [path])

    def test_keep_verified_error_even_when_image_present_absent_or_rejected(self):
        first = dict(job(status="error"), robotClientUuid="machine", endTime="2026-10-18 07:45:00")
        for image in ("present", "absent", "download_error"):
            row = first.copy()
            record = {"job": first.copy(), "handlingStatus": "pending", "aiState": "done"}
            if image == "present":
                picture = Path(self.directory.name) / "screenshots" / "old-run.png"
                picture.parent.mkdir()
                picture.write_bytes(b"\x89PNG\r\n\x1a\noriginal")
                record["job"]["screenshotPath"] = str(picture)
            client = Mock(source="plugin", mode="fallback")
            api = client.api_factory.return_value
            detail = dict(first, jobRemark="报表加载失败 token=unsafe")
            if image != "absent":
                detail["screenshotUrl"] = "test://local"
            api.query_job.return_value = detail
            api.download_screenshot.side_effect = TimeoutError()
            monitor._supplement_evidence(client, [record], [row], [first], manual=True)
            for source in (row, record["job"]):
                self.assertEqual(source["remark"], "报表加载失败 …")
            self.assertNotIn("unsafe", str(record))
            self.assertEqual((record["handlingStatus"], record["aiState"]), ("pending", "done"))
            self.assertEqual(api.download_screenshot.call_count, int(image == "download_error"))
            client.retry_job.assert_not_called()

    def test_summary_is_never_taken_from_a_different_attempt(self):
        first = dict(job(status="error"), robotClientUuid="machine", endTime="2026-10-18 07:45:00")
        client = Mock(source="plugin", mode="fallback")
        api = client.api_factory.return_value
        existing = dict(first, screenshotPath="existing")
        record = {"job": existing.copy()}
        for change in ({"status": "finish"}, {"robotClientUuid": "mismatch"},
                       {"endTime": "2026-10-18 07:45:03"}, {"jobUuid": "different"}):
            api.query_job.return_value = {**first, **change, "remark": "不应采用"}
            monitor._supplement_evidence(client, [record], [first.copy()], [first], manual=True)
            self.assertEqual(record["job"], existing)
        api.download_screenshot.assert_not_called()

    def test_manual_sync_retains_late_summary_without_rerunning_analysis(self):
        first = dict(job(status="error"), endTime="2026-10-18 07:45:00", screenshotPath="already-local")
        storage.write_json("run_records.json", [first])
        storage.write_ndjson("anomalies.ndjson", [{"job": first, "needsAttention": True, "aiState": "done"}])
        self.client.query_job.side_effect = [dict(first, remark="延迟返回的报错"), first.copy()]
        with patch.object(monitor, "analyze") as analyze:
            for _ in range(2):
                self.assertTrue(monitor.sync_pending()["ok"])
            analyze.assert_not_called()
        record, = storage.read_ndjson("anomalies.ndjson")
        self.assertEqual(record["job"]["remark"], "延迟返回的报错")
        self.assertEqual(record["job"]["screenshotPath"], "already-local")
        self.assertEqual(record["aiState"], "done")

    def test_later_detail_cannot_erase_list_summary_on_same_failure(self):
        first = dict(job(status="error"), robotClientUuid="machine", endTime="2026-10-18 07:45:00")
        client = Mock(source="plugin", mode="plugin")
        record = {"job": first.copy()}
        earlier = dict(first, jobRemark="窗口加载超时")
        monitor._supplement_evidence(client, [record], [first.copy()], [earlier, first])
        self.assertEqual(record["job"]["remark"], "窗口加载超时")
        client.api_factory.assert_not_called()

    def test_scan_uses_configured_loop_threshold(self):
        rows = [job(str(i), "error") for i in range(3)]
        task = "每日0-8点-2h/次_示例_测试组_申请确认"
        for i, row in enumerate(rows):
            row["taskName"] = task
            row["triggerTime"] = f"2026-10-18 08:{i}0:00"
        storage.write_json("run_records.json", rows)
        self.client.query_job.side_effect = lambda uid: {"jobUuid": uid, "status": "error"}
        with patch.object(monitor, "load_settings", return_value={"loop_error_threshold": 3, "loop_task_names": [task]}):
            self.scan()
        attention = [r for r in storage.read_ndjson("anomalies.ndjson") if r.get("needsAttention")]
        self.assertEqual([r["job"]["jobUuid"] for r in attention], ["2"])

    def test_unexecuted_child_retains_cancel_evidence_and_resolves_only_its_own_success(self):
        child = job("cancelled", "cancel")
        child.pop("startTime")
        sibling = job("sibling", "finish")
        sibling["robotUuid"] = "another-app"
        storage.write_json("run_records.json", [child, sibling])
        self.client.query_job.side_effect = None
        self.client.query_job.return_value = {"jobUuid": "cancelled", "status": "cancel"}
        with patch.object(monitor, "analyze") as analyze:
            monitor.run_scan(force=True, analyze_ai=True)
            analyze.assert_not_called()
        saved = storage.read_ndjson("anomalies.ndjson")
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["job"]["status"], "cancel")
        self.assertFalse(saved[0]["resolved"])
        self.assertTrue(saved[0]["needsAttention"])
        self.assertEqual(saved[0]["aiState"], "skipped_not_executed")
        self.client.query_job.return_value = {"jobUuid": "cancelled", "status": "finish", "startTime": "2026-10-18 10:00:00"}
        self.scan()
        saved = storage.read_ndjson("anomalies.ndjson")[0]
        self.assertTrue(saved["resolved"])
        self.assertEqual(saved["resolution"]["successJobUuid"], "cancelled")
        self.assertEqual(saved["job"]["status"], "cancel")
        self.client.retry_job.assert_not_called()

    def test_cached_cancellation_is_recorded_even_when_detail_is_already_successful(self):
        child = job("cancelled", "cancel")
        child.pop("startTime")
        sibling = job("sibling", "finish")
        sibling["robotUuid"] = "another-app"
        storage.write_json("run_records.json", [child, sibling])
        self.client.query_job.side_effect = None
        self.client.query_job.return_value = {"jobUuid": "cancelled", "status": "finish"}
        self.scan()
        saved = storage.read_ndjson("anomalies.ndjson")[0]
        self.assertEqual(saved["job"]["status"], "cancel")
        self.assertTrue(saved["resolved"])
        self.client.query_job.assert_called_once_with("cancelled")

    def test_previous_day_running_job_becomes_timeout_anomaly_outside_incremental_window(self):
        original = job()
        storage.write_json("run_records.json", [original])
        self.client.query_job.side_effect = None
        self.client.query_job.return_value = {
            "jobUuid": "old-run", "status": "error", "taskName": None, "triggerTime": None,
            "robotName": "库存应用", "endTime": "2026-10-18 08:30:35",
            "remark": "应用运行超出设定时长：60 分钟", "screenshotUrl": "test://screenshot"}
        self.client.download_screenshot.return_value = "test.png"
        result = self.scan()
        self.client.query_job.assert_called_once_with("old-run")
        saved = storage.read_ndjson("anomalies.ndjson")[0]
        self.assertEqual(saved["job"]["taskName"], original["taskName"])
        self.assertEqual(saved["job"]["triggerTime"], original["triggerTime"])
        self.assertEqual(saved["job"]["status"], "error")
        self.assertEqual(saved["job"]["endTime"], "2026-10-18 08:30:35")
        self.assertEqual(saved["job"]["screenshotPath"], "test.png")
        self.assertTrue(saved["needsAttention"])
        self.assertEqual(saved["handlingStatus"], "pending")
        self.assertEqual(result["activeTracking"]["terminal"], 1)
        self.assertEqual(result["fetched"], 0)
        self.assertEqual([n["type"] for n in result["notifications"]], ["new_error"])
        self.client.retry_job.assert_not_called()
        again = self.scan()
        self.assertEqual(again["activeTracking"]["queried"], 0)
        self.assertEqual(again["notifications"], [])
        self.assertEqual(len(storage.read_ndjson("anomalies.ndjson")), 1)

    def test_waiting_running_finished_survives_repeated_scans_and_stops_tracking(self):
        storage.write_json("run_records.json", [job(status="waiting")])
        self.client.query_job.side_effect = [dict(job(status="running")), dict(job(status="finish"))]
        first = self.scan()
        self.assertEqual(first["activeTracking"]["remaining"], 1)
        self.assertTrue(storage.read_json("run_records.json", [])[0]["executionTracking"]["pending"])
        second = self.scan()
        self.assertEqual(second["activeTracking"]["terminal"], 1)
        self.assertFalse(storage.read_json("run_records.json", [])[0]["executionTracking"]["pending"])
        self.client.query_job.reset_mock()
        third = self.scan()
        self.client.query_job.assert_not_called()
        self.assertEqual(third["activeTracking"]["tracked"], 0)
        self.assertEqual(storage.read_ndjson("anomalies.ndjson"), [])

    def test_all_waiting_and_stopping_aliases_are_tracked_until_stopped(self):
        for status in ("created", "running", "waiting", "wait", "pending", "queued", "stopping", "cancelling", "canceling"):
            with self.subTest(status=status):
                rows = [job(status=status)]
                self.client.query_job.side_effect = None
                self.client.query_job.return_value = {"jobUuid": "old-run", "status": "stopped"}
                observations, stats = monitor._refresh_active_jobs(rows, [], self.client)
                self.assertEqual(rows[0]["status"], "stopped")
                self.assertFalse(rows[0]["executionTracking"]["pending"])
                self.assertEqual(stats["terminal"], 1)
                self.assertEqual(len(observations), 1)

    def test_first_seen_unknown_or_empty_state_is_followed_without_existing_marker(self):
        for status in ("future-provider-state", "", None):
            with self.subTest(status=status):
                rows = [job(status=status)]
                self.client.query_job.side_effect = None
                self.client.query_job.return_value = {"jobUuid": "old-run", "status": "finish"}
                _, stats = monitor._refresh_active_jobs(rows, [], self.client)
                self.assertEqual(stats["terminal"], 1)
                self.assertFalse(rows[0]["executionTracking"]["pending"])

    def test_created_execution_with_no_start_time_becomes_queue_timeout_anomaly(self):
        created = job(status="created")
        created["startTime"] = None
        storage.write_json("run_records.json", [created])
        self.client.query_job.side_effect = None
        self.client.query_job.return_value = {"jobUuid": "old-run", "status": "error", "startTime": None,
                                             "endTime": None, "remark": "任务等待运行超时"}
        result = self.scan()
        anomaly = storage.read_ndjson("anomalies.ndjson")[0]
        self.assertTrue(anomaly["needsAttention"])
        self.assertEqual(anomaly["handlingStatus"], "pending")
        self.assertIsNone(anomaly["job"]["startTime"])
        self.assertEqual(result["activeTracking"]["terminal"], 1)
        self.client.query_job.assert_called_once_with("old-run")

    def test_created_query_failure_keeps_waiting_label_and_tracking(self):
        rows = [job(status="created")]
        self.client.query_job.side_effect = RuntimeError("offline")
        _, stats = monitor._refresh_active_jobs(rows, [], self.client)
        self.assertTrue(rows[0]["executionTracking"]["pending"])
        self.assertEqual(rows[0]["statusCn"], "等待调度")
        self.assertEqual(stats["queryFailed"], 1)

    def test_only_known_terminal_states_are_excluded(self):
        rows = [job(str(i), state) for i, state in enumerate(
            ("finish", "finished", "success", "completed", "error", "failed", "fail", "timeout",
             "stop", "stopped", "cancel", "cancelled", "canceled"))]
        _, stats = monitor._refresh_active_jobs(rows, [], self.client)
        self.client.query_job.assert_not_called()
        self.assertEqual(stats["tracked"], 0)

    def test_query_failure_or_wrong_id_keeps_old_state_and_retries_next_scan(self):
        for response in (RuntimeError("offline"), {}, {"jobUuid": "wrong", "status": "finish"}):
            with self.subTest(response=type(response).__name__):
                storage.write_json("run_records.json", [job()])
                self.client.query_job.side_effect = response if isinstance(response, Exception) else None
                self.client.query_job.return_value = response
                failed = self.scan()
                cached = storage.read_json("run_records.json", [])[0]
                self.assertEqual(cached["status"], "running")
                self.assertTrue(cached["executionTracking"]["pending"])
                self.assertEqual(failed["activeTracking"]["queryFailed"], 1)
                self.client.query_job.side_effect = None
                self.client.query_job.return_value = {"jobUuid": "old-run", "status": "finish"}
                self.assertEqual(self.scan()["activeTracking"]["terminal"], 1)

    def test_unknown_status_does_not_end_tracking(self):
        storage.write_json("run_records.json", [job()])
        self.client.query_job.side_effect = [{"jobUuid": "old-run", "status": "new-provider-state"},
                                            {"jobUuid": "old-run", "status": "finish"}]
        self.assertEqual(self.scan()["activeTracking"]["remaining"], 1)
        self.assertEqual(self.scan()["activeTracking"]["terminal"], 1)

    def test_fresh_list_status_avoids_duplicate_detail_query(self):
        previous = job()
        previous["executionTracking"] = {"pending": True}
        rows = [monitor._merge_detail(previous, {"jobUuid": "old-run", "status": "finish"})]
        _, stats = monitor._refresh_active_jobs(rows, [job(status="finish")], self.client)
        self.client.query_job.assert_not_called()
        self.assertFalse(rows[0]["executionTracking"]["pending"])
        self.assertEqual(stats["fromList"], 1)

    def test_new_running_list_record_is_persisted_and_followed_next_scan(self):
        self.client.list_jobs.return_value = [job()]
        first = self.scan()
        self.client.query_job.assert_not_called()
        self.assertEqual(first["activeTracking"]["remaining"], 1)
        self.client.list_jobs.return_value = []
        self.client.query_job.side_effect = None
        self.client.query_job.return_value = job(status="finish")
        self.assertEqual(self.scan()["activeTracking"]["terminal"], 1)

    def test_active_tracking_has_no_anomaly_batch_limit_and_does_not_query_terminal_rows(self):
        rows = [job(str(i)) for i in range(60)] + [job("done", "finish")]
        self.client.query_job.side_effect = lambda uid: {"jobUuid": uid, "status": "finish"}
        _, stats = monitor._refresh_active_jobs(rows, [], self.client)
        self.assertEqual(stats["queried"], 60)
        self.assertEqual(stats["terminal"], 60)
        self.assertNotIn("done", [c.args[0] for c in self.client.query_job.call_args_list])

    def test_recycled_execution_is_not_recreated_after_tracking_observes_error(self):
        storage.write_json("run_records.json", [job()])
        storage.write_ndjson("recycle_bin.ndjson", [{"job": job(status="error")}])
        self.client.query_job.side_effect = None
        self.client.query_job.return_value = job(status="error")
        result = self.scan()
        self.assertEqual(storage.read_ndjson("anomalies.ndjson"), [])
        self.assertEqual(result["notifications"], [])

    def test_tracked_loop_error_still_requires_five_errors_and_never_uses_ai(self):
        rows = []
        previous = []
        for index in range(5):
            row = job(str(index), "error" if index < 4 else "running")
            row["taskName"] = "20min_loop"
            row["triggerTime"] = f"2026-10-18 0{index}:00:00"
            rows.append(row)
            if index < 4:
                previous.append({"job": copy.deepcopy(row), "handlingStatus": "pending", "needsAttention": False})
        storage.write_json("run_records.json", rows)
        storage.write_ndjson("anomalies.ndjson", previous)
        self.client.query_job.side_effect = None
        self.client.query_job.return_value = {"jobUuid": "4", "taskName": None, "status": "error"}
        with patch.object(monitor, "analyze") as ai:
            result = monitor.run_scan(force=True, analyze_ai=True)
        saved = storage.read_ndjson("anomalies.ndjson")
        attention = [r for r in saved if r.get("needsAttention")]
        self.assertEqual([r["job"]["jobUuid"] for r in attention], ["4"])
        self.assertEqual(attention[0]["job"]["consecutiveErrorCount"], 5)
        self.assertEqual(result["activeTracking"]["terminal"], 1)
        self.assertEqual([call.args[0] for call in self.client.query_job.call_args_list].count("4"), 1)
        self.assertEqual(result["terminalSync"]["queried"], 4)
        ai.assert_not_called()
        self.client.retry_job.assert_not_called()

    def test_record_save_failure_does_not_advance_checkpoint(self):
        storage.write_json("run_records.json", [job()])
        before = copy.deepcopy(storage.read_json("monitor_state.json", {}))
        self.client.query_job.side_effect = None
        self.client.query_job.return_value = job(status="finish")
        real_write = monitor.write_json

        def write(name, value):
            if name == "run_records.json":
                raise OSError("disk failure")
            return real_write(name, value)

        with patch.object(monitor, "write_json", side_effect=write):
            with self.assertRaises(OSError):
                self.scan()
        self.assertEqual(storage.read_json("monitor_state.json", {}), before)
        self.assertEqual(storage.read_json("run_records.json", [])[0]["status"], "running")

    def test_discovery_saved_before_ai_and_manual_handling_during_ai_wins(self):
        self.client.list_jobs.return_value = [job(status="error")]
        self.client.query_job.side_effect = None
        self.client.query_job.return_value = job(status="error")

        def analyze_pending(anomalies, rows, settings):
            saved = storage.read_ndjson("anomalies.ndjson")
            self.assertEqual(saved[0]["job"]["status"], "error")
            self.assertEqual(storage.read_json("monitor_state.json", {})["completedThrough"], NOW.isoformat())
            self.assertTrue(storage.read_json("monitor_status.json", {})["ok"])
            saved[0].update({"handlingStatus": "ignored", "resolved": True, "handlingUpdatedAt": NOW.isoformat()})
            storage.write_ndjson("anomalies.ndjson", saved)
            anomalies[0]["aiState"] = "done"
            return anomalies, []

        with patch.object(monitor, "_analyze_pending", side_effect=analyze_pending):
            monitor.run_scan(force=True, analyze_ai=True)
        self.assertEqual(storage.read_ndjson("anomalies.ndjson")[0]["handlingStatus"], "ignored")

    def test_historical_backfill_does_not_recreate_expired_anomalies(self):
        old = job(status="error")
        old["triggerTime"] = "2026-09-01 07:30:00"
        storage.write_json("run_records.json", [old])
        self.scan()
        self.client.query_job.assert_not_called()
        self.assertEqual(storage.read_ndjson("anomalies.ndjson"), [])
        self.assertEqual(len(storage.read_json("run_records.json", [])), 1)
