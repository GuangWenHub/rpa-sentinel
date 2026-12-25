"""No credentials, network, on-disk production data, model or real dispatch."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from rpa_monitor import config, monitor, retry, storage, web_actions as actions
from rpa_monitor.web_records import row_revision, WebRecords


class LiveActionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.client = Mock()
        self.client.query_job.side_effect = lambda _: dict(self.detail)
        self.client._post.side_effect = self.endpoint
        self.client.retry_job.return_value = {}
        self.clock = 1_900_000_000_000
        self.model = Mock(return_value={"summary": "分析完成", "suggestions": ["检查条件"]})
        for obj, key, value in (
            (config, "DATA_DIR", self.root), (storage, "DATA_DIR", self.root),
            (config, "AUTOMATION_DIR", self.root), (config, "SCREENSHOT_DIR", self.root / "screenshots"),
            (config, "SETTINGS_FILE", self.root / "settings.json"),
            (config, "ENV_FILE", self.root / ".env"),
            (actions, "load_settings", lambda: {"loop_task_names": []}),
            (actions, "analyze", self.model), (actions, "_now", lambda: self.clock),
            (actions, "YingdaoClient", lambda: self.client), (retry, "YingdaoClient", lambda: self.client),
        ):
            p = patch.object(obj, key, value)
            p.start()
            self.addCleanup(p.stop)
        self.web = actions.WebActions()
        self.machine = {"robotClientUuid": "machine", "robotClientName": "unit", "status": "idle"}
        self.queue = {"hasData": False, "dataList": []}
        self.init()

    def init(self, state="error"):
        self.job = {"jobUuid": "run", "taskName": "测试流程", "status": state, "robotUuid": "app",
                    "robotClientUuid": "machine", "robotClientName": "unit", "remark": "失败 token=private"}
        self.detail = {**self.job, "robotParams": {"inputs": [{"name": "a", "value": "value-only", "type": "str"}]}}
        self.record = {"job": self.job, "needsAttention": True} if state == "error" else None
        self.save()

    def save(self):
        (self.root / "run_records.json").write_text(json.dumps([self.job]), encoding="utf-8")
        (self.root / "anomalies.ndjson").write_text(json.dumps(self.record) if self.record else "", encoding="utf-8")

    def endpoint(self, path, body, **kwargs):
        if path.endswith("/client/query"):
            self.assertEqual(body, {"robotClientUuid": "machine"})
            return {"data": self.machine}
        if path.endswith("/schedule/list"):
            rows = self.candidates if body["enabled"] else []
            return {"data": rows, "page": {"total": len(rows)}}
        if path.endswith("/schedule/detail"):
            self.assertEqual(body, {"scheduleUuid": "plan"})
            return {"data": self.plan}
        if path.endswith("/job/list") and "scheduleUuid" in body:
            self.assertEqual(body["scheduleUuid"], "plan")
            return {"data": {"dataList": self.scoped_runs, "hasData": False}}
        if path.endswith("/job/list"):
            self.assertEqual(body["robotClientUuid"], "machine")
            self.assertIn("waiting", body["statusList"])
            return {"data": self.queue}
        if path.endswith("/job/stop"):
            self.assertEqual(body, {"jobUuid": "run"})
            self.assertEqual(kwargs, {"require_data": False})
            return {"success": True, "code": 200}
        if path.endswith("/job/start"):
            return {"data": {"jobUuid": "new-job"}}
        self.fail(path)

    def body(self, kind="retry"):
        return {"id": "run", "revision": row_revision(self.job, self.record), "ticket": str(uuid4()),
                "confirmed": True, "kind": kind, "state": actions.status_cn(self.job["status"]), "time": {"delay": "10"}}

    def history(self):
        return self.web.handle("schedules", {})["items"]

    def read_result(self, refresh=True):
        result = self.web.handle("schedules", {"refresh": refresh})["items"][0]
        self.assertEqual(result["state"], "accepted")
        return result["execution"]

    def time_at(self, seconds):
        return datetime.fromtimestamp(self.clock / 1000 + seconds).isoformat()

    def test_results_reject_original_failure_and_follow_live_state_to_success(self):
        self.partial_run()
        self.web.handle("action", self.body())
        self.assertEqual(self.read_result()["status"], "待回传")
        self.detail.update(status="waiting", startTime=None, endTime=None)
        self.assertEqual(self.read_result()["status"], "等待调度")
        self.detail.update(status="running", startTime=self.time_at(1))
        self.assertEqual(self.read_result()["status"], "运行中")
        self.detail.update(status="finish", endTime=self.time_at(47))
        result = self.read_result()
        self.assertEqual(result["status"], "运行成功")
        self.assertEqual(result["end"] - result["start"], 46000)
        self.client.query_job.reset_mock()
        self.web = actions.WebActions()
        self.detail["status"] = "error"
        self.assertEqual(self.read_result()["status"], "运行成功")
        self.client.query_job.assert_not_called()
        self.client.retry_job.assert_called_once_with("run")
        self.assertTrue(actions.reserved_for_manual(self.job))

    def test_results_bind_returned_retry_id_and_keep_verified_state_on_error(self):
        self.client.retry_job.return_value = {"newJobUuid": "child"}
        self.web.handle("action", self.body())
        self.detail.update(status="finish")
        self.assertEqual(self.read_result()["status"], "待回传")
        self.client.query_job.assert_called_with("child")
        self.detail.update(jobUuid="child", robotUuid="changed")
        self.assertEqual(self.read_result()["status"], "待回传")
        self.detail.update(robotUuid="app", status="running", startTime=self.time_at(1))
        self.assertEqual(self.read_result()["status"], "运行中")
        self.client.query_job.side_effect = TimeoutError("private")
        stale = self.read_result()
        self.assertEqual(stale["status"], "运行中")
        self.assertIn("读取失败", stale["warning"])
        self.assertNotIn("private", str(stale))
        self.client.retry_job.assert_called_once_with("run")

    def test_results_accept_local_failure_and_do_not_refresh_terminal_again(self):
        self.partial_run()
        self.web.handle("action", self.body())
        self.job.update(startTime=self.time_at(1), endTime=self.time_at(61))
        self.save()
        self.client.query_job.reset_mock()
        self.assertEqual(self.read_result(False)["status"], "运行失败")
        self.assertEqual(self.read_result()["status"], "运行失败")
        self.client.query_job.assert_not_called()

    def test_results_distinguish_two_legacy_idle_tickets_for_same_execution(self):
        self.partial_run()
        with closing(actions._connect()) as db, db:
            for n in (0, 1):
                created = self.clock + n * 600000
                db.execute("INSERT INTO actions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                           (str(uuid4()), "run", "idle", "accepted", "one", "unit",
                            "v", "e", created, created, 0, ""))
        storage.write_json("retry_chains.json", {"run": {"history": [
            {"mode": "manual", "job_uuid": "run", "submitted_at": self.time_at(40)},
            {"mode": "manual", "job_uuid": "run", "submitted_at": self.time_at(640)}]}})
        self.job.update(status="finish", startTime=self.time_at(643), endTime=self.time_at(660),
                        failureEvents=[{"start": self.clock + 42000, "end": self.clock + 80000}])
        self.save()
        newer, older = [item["execution"] for item in self.history()]
        self.assertEqual((newer["status"], older["status"]), ("运行成功", "运行失败"))
        self.assertEqual(older["start"], self.clock + 42000)
        self.assertEqual(newer["sent"], self.clock + 640000)
        self.assertFalse(self.client.mock_calls)

    def test_results_never_assume_later_success_for_prior_submission_or_other_uid(self):
        self.partial_run()
        self.web.handle("action", self.body())
        storage.write_json("retry_chains.json", {"run": {"history": [
            {"mode": "ai_auto", "job_uuid": "run", "submitted_at": self.time_at(40)}]}})
        self.job.update(status="finish", startTime=self.time_at(41), endTime=self.time_at(65))
        self.save()
        self.client.query_job.reset_mock()
        result = self.read_result()
        self.assertFalse(result["active"])
        self.assertIn("后续重试", result["warning"])
        self.assertNotEqual(result["status"], "运行成功")
        self.client.query_job.assert_not_called()

    def test_results_for_stopped_and_independent_execution(self):
        self.init("running")
        self.web.handle("action", self.body("stop"))
        self.detail.update(status="stopped", endTime=self.time_at(8))
        self.assertEqual(self.read_result()["status"], "已停止")
        self.init("finish")
        self.clock += 50000
        self.web.handle("action", self.body("again"))
        self.detail.update(jobUuid="new-job", status="running", startTime=self.time_at(1))
        result = self.read_result()
        self.assertEqual(result["status"], "运行中")
        self.client.query_job.assert_called_with("new-job")

    def test_results_skip_ambiguous_legacy_retry_and_ignore_manual_resolution(self):
        self.web.handle("action", self.body())
        with closing(actions._connect()) as db, db:
            db.execute("DELETE FROM action_results")
        self.record["handlingStatus"] = "resolved"
        self.save()
        storage.write_json("retry_chains.json", {"run": {"history": [
            {"mode": "manual", "job_uuid": "run", "submitted_at": self.time_at(1)},
            {"mode": "manual", "job_uuid": "run", "submitted_at": self.time_at(2)}]}})
        self.client.query_job.reset_mock()
        self.assertEqual(self.read_result()["status"], "待核实")
        self.client.query_job.assert_not_called()

    def test_results_limit_online_refresh_and_rotate(self):
        self.create_batch("retry", 5)
        self.clock += 600000
        self.web.tick()
        self.client.query_job.reset_mock()
        self.web.handle("schedules", {})
        self.client.query_job.assert_not_called()
        self.web.handle("schedules", {"refresh": True})
        self.assertEqual(self.client.query_job.call_count, 4)
        self.clock += 15000
        self.web.handle("schedules", {"refresh": True})
        self.assertEqual(len({c.args[0] for c in self.client.query_job.call_args_list}), 5)
        self.assertEqual(self.client.retry_job.call_count, 5)

    def test_results_require_fresh_evidence_for_timeout_without_start_or_end(self):
        self.web.handle("action", self.body())
        self.detail.update(status="error", remark="任务等待运行超时", startTime=None, endTime=None)
        self.assertEqual(self.read_result()["status"], "待回传")
        self.detail.update(status="waiting", remark="")
        self.assertEqual(self.read_result()["status"], "等待调度")
        self.detail.update(status="error", remark="任务等待运行超时")
        self.assertEqual(self.read_result()["status"], "运行失败")
        self.client.retry_job.assert_called_once_with("run")

    def test_results_saved_terminal_survives_unreadable_chain_after_restart(self):
        self.web.handle("action", self.body())
        self.detail.update(status="finish", startTime=self.time_at(3), endTime=self.time_at(17))
        self.assertEqual(self.read_result()["status"], "运行成功")
        self.web = actions.WebActions()
        (self.root / "retry_chains.json").write_text("{", encoding="utf-8")
        self.client.query_job.reset_mock()
        self.assertEqual(self.read_result()["status"], "运行成功")
        self.client.query_job.assert_not_called()

    def test_results_never_replay_unknown_and_never_query_waiting(self):
        self.client.retry_job.side_effect = TimeoutError()
        self.web.handle("action", self.body())
        self.client.query_job.reset_mock()
        self.assertEqual(self.web.handle("schedules", {"refresh": True})["items"][0]["state"], "unknown")
        self.client.query_job.assert_not_called()
        self.client.retry_job.assert_called_once_with("run")

    def test_nominal_retry_uses_original_id_even_with_missing_data(self):
        body = self.body()
        result = self.web.handle("action", body)
        self.assertEqual(result["state"], "accepted")
        self.client.retry_job.assert_called_once_with("run")
        self.assertEqual(retry.automatic_retry_count("run"), 0)
        self.assertEqual(retry.retry_count("run"), 1)
        with self.assertRaises(ValueError):
            self.web.handle("action", body)
        with self.assertRaises(ValueError):
            self.web.handle("action", self.body())
        self.assertEqual(self.client.retry_job.call_count, 1)

    def test_reject_stale_missing_recycled_or_unconfirmed(self):
        for update in ({"confirmed": 1}, {"state": "已停止"}, {"id": "other"}, {"revision": ""}, {"kind": "/dispatch"},
                       {"ticket": "bad"}, {"kind": "idle"}):
            with self.assertRaises(ValueError):
                self.web.handle("action", {**self.body(), **update})
        (self.root / "recycle_bin.ndjson").write_text(json.dumps(self.record))
        with self.assertRaises(ValueError):
            self.web.handle("action", self.body())
        self.assertFalse(self.client.mock_calls)

    def test_ambiguous_ai_retry_blocks_single_and_selected_actions(self):
        self.record["autoRetry"] = {"submission": "unknown"}
        self.save()
        with self.assertRaisesRegex(ValueError, "待核实"):
            self.web.handle("action", self.body())
        for kind in ("idle", "retry"):
            result = self.web.handle("schedule", {**self.body(kind), "batchEpoch": 1})
            self.assertEqual(result["state"], "skipped")
        self.assertFalse(self.client.mock_calls)
        self.assertFalse(self.history())

    def test_live_revision_matches_table_view(self):
        table = WebRecords()
        for view in ("runs", "errors"):
            row = table.handle("records", {"view": view})["rows"][0]
            self.assertEqual(row["revision"], self.body()["revision"])

    def test_remote_identity_change_and_finished_job_fail_closed(self):
        for update in ({"jobUuid": "other"}, {"robotUuid":"other"}, {"robotClientUuid":"other"},
                       {"status":"finish"}, {"startTime":"new"}):
            self.client.query_job.side_effect = None
            self.client.query_job.return_value = {**self.detail, **update}
            self.assertEqual(self.web.handle("action", self.body())["state"], "skipped")
        self.client.retry_job.assert_not_called()

    def test_queue_survives_restart_and_skips_marked_resolved(self):
        self.web.handle("schedule", self.body())
        self.assertTrue(actions.reserved_for_manual(self.job))
        self.record["handlingStatus"] = "resolved"
        self.save()
        self.clock += 600_000
        self.assertEqual(actions.WebActions().tick()["state"], "skipped")
        self.assertFalse(self.client.mock_calls)
        self.assertFalse(actions.reserved_for_manual(self.job))

    def test_pending_prevents_automatic_retry_and_duplicate_booking(self):
        self.web.handle("schedule", self.body())
        with self.assertRaises(ValueError):
            self.web.handle("schedule", self.body())
        with patch.object(monitor, "automatic_retry") as automatic, \
                patch.object(monitor, "analyze", return_value={"allow_retry": True}):
            monitor._analyze_pending([self.record], [], {"ai_auto_retry": True})
            automatic.assert_not_called()

    def test_schedule_release_and_cancel(self):
        body = self.body()
        self.web.handle("schedule", body)
        with self.assertRaises(ValueError):
            self.web.handle("action", self.body())
        self.web.handle("cancel-schedule", body)
        self.assertEqual(self.history()[0]["state"], "cancelled")
        self.assertFalse(actions.reserved_for_manual(self.job))
        self.clock += 600_000
        self.assertIsNone(self.web.tick())
        self.assertFalse(self.client.mock_calls)

    def partial_run(self, *missing):
        self.job.update(startTime="2025-01-01 08:00:00", endTime="2025-01-01 08:01:00")
        self.detail.update(self.job)
        for key in missing:
            del self.job[key]
        self.save()

    def test_idle_binds_partial_execution_across_restart_and_local_refresh(self):
        self.partial_run("robotUuid")
        originals = {p: p.read_bytes() for p in self.root.iterdir()}
        body = self.body("idle")
        result = self.web.handle("schedule", body)
        self.assertEqual(result["state"], "waiting")
        self.client.query_job.assert_called_once_with("run")
        self.client.retry_job.assert_not_called()
        for path, data in originals.items():
            self.assertEqual(path.read_bytes(), data)
        self.assertTrue(actions.reserved_for_manual(self.job))
        with self.assertRaises(ValueError):
            self.web.handle("schedule", self.body("idle"))
        self.client.query_job.assert_called_once()
        self.machine["status"] = "running"
        self.assertEqual(actions.WebActions().tick()["state"], "waiting")
        self.client.query_job.assert_called_once()
        # A later list response can supply the missing field without changing the attempt.
        earlier = dict(self.job)
        self.job["robotUuid"] = "app"
        self.save()
        self.machine.update(status="idle", jobUuid="run")
        self.clock += 30000
        self.assertEqual(actions.WebActions().tick()["state"], "accepted")
        self.assertTrue(actions.reserved_for_manual(earlier))
        self.assertTrue(actions.reserved_for_manual(self.job))
        self.assertFalse(actions.reserved_for_manual(dict(earlier, endTime="2025-01-02 08:01:00")))
        self.assertIsNone(self.web.tick())
        self.client.retry_job.assert_called_once_with("run")
        self.assertNotIn("value-only", str(self.history()))

    def test_idle_retained_reference_requires_terminal_same_machine_and_empty_queue(self):
        self.partial_run("robotUuid", "robotClientUuid")
        self.machine["jobUuid"] = "previous"
        self.web.handle("schedule", self.body("idle"))
        previous = dict(self.detail, jobUuid="previous", status="finish")
        self.client.query_job.side_effect = lambda uid: self.detail if uid == "run" else previous
        for change in ({"status": "running"}, {"status": "stopping"}, {"status": "waiting"},
                       {"status": "unknown"}, {"robotClientUuid": "other"}, {"jobUuid": "other"},
                       {"endTime": None}, {"endTime": "invalid"}, {"endTime": "2099-01-01 00:00:00"}):
            previous = {**self.detail, "jobUuid": "previous", "status": "finish", **change}
            self.assertEqual(self.web.tick()["state"], "waiting")
            self.clock += 30000
        previous = dict(self.detail, jobUuid="previous", status="error")
        self.queue = {"hasData": False, "dataList": [{"status": "waiting"}]}
        self.assertEqual(self.web.tick()["state"], "waiting")
        self.client.retry_job.assert_not_called()
        self.clock += 30000
        self.queue["dataList"] = []
        self.assertEqual(self.web.tick()["state"], "accepted")
        self.client.retry_job.assert_called_once_with("run")

    def test_partial_identity_rejected_before_booking_on_incomplete_or_conflicting_detail(self):
        self.partial_run("robotUuid")
        for update in ({"status": "finish"}, {"jobUuid": "other"}, {"robotUuid": None},
                       {"robotClientUuid": "other"}, {"robotUuid": " "},
                       {"startTime": None}, {"endTime": "2025-01-01 08:03:00"}):
            self.client.query_job.side_effect = lambda uid: {**self.detail, **update}
            with self.assertRaises(ValueError):
                self.web.handle("schedule", self.body("idle"))
        self.client.query_job.side_effect = TimeoutError("private")
        with self.assertRaisesRegex(ValueError, "影刀 API") as caught:
            self.web.handle("schedule", self.body("idle"))
        self.assertNotIn("private", str(caught.exception))
        self.record["job"] = dict(self.job, robotUuid="conflicting")
        self.save()
        self.client.query_job.side_effect = lambda uid: self.detail
        with self.assertRaises(ValueError):
            self.web.handle("schedule", self.body("idle"))
        self.assertFalse(self.history())
        self.client.retry_job.assert_not_called()

    def test_retry_rechecks_partial_binding_before_sending(self):
        self.partial_run("robotUuid")
        self.web.handle("schedule", self.body("idle"))
        self.detail["robotUuid"] = "different"
        self.assertEqual(actions.WebActions().tick()["state"], "skipped")
        self.detail["robotUuid"] = "app"
        self.web.handle("schedule", self.body("idle"))
        self.job["robotUuid"] = "different"
        self.save()
        self.assertEqual(self.web.tick()["state"], "skipped")
        self.client.retry_job.assert_not_called()

    def test_partial_idle_batch_waits_after_first_acceptance(self):
        self.partial_run("robotUuid")
        self.machine["jobUuid"] = "run-0"
        self.create_batch("idle", 2)
        self.web.tick()
        self.client.retry_job.assert_called_once()
        self.assertEqual(sorted(i["state"] for i in self.history()), ["accepted", "waiting"])

    def waiting_timeout(self, *, complete=False):
        stamp = "2025-01-01 08:00:00"
        self.job.update(triggerTime=stamp, remark="任务等待运行超时。原因：机器人未连接")
        self.detail.update(createTime=stamp, remark=self.job["remark"], startTime=None, endTime=None)
        if not complete:
            self.job.pop("robotUuid")
        self.save()

    def test_unstarted_timed_retry_uses_creation_not_fabricated_run_times(self):
        self.waiting_timeout()
        body = self.body()
        self.machine["status"] = "offline"
        self.assertEqual(self.web.handle("schedule", body)["state"], "waiting")
        self.client.query_job.assert_called_once_with("run")
        self.assertIsNone(self.web.tick())
        self.machine["status"] = "idle"
        self.clock += 600000
        self.assertEqual(actions.WebActions().tick()["state"], "accepted")
        self.assertEqual(self.client.query_job.call_count, 2)
        self.client.retry_job.assert_called_once_with("run")
        self.assertTrue(actions.reserved_for_manual(self.job))
        self.assertNotIn("startTime", storage.read_json("run_records.json", [])[0])
        with self.assertRaises(ValueError):
            self.web.handle("schedule", self.body("idle"))

    def test_unstarted_idle_retry_waits_until_reconnected_and_queue_empty(self):
        self.waiting_timeout()
        self.machine.update(status="offline", jobUuid="run")
        self.assertEqual(self.web.handle("schedule", self.body("idle"))["state"], "waiting")
        self.assertEqual(self.web.tick()["state"], "waiting")
        self.job.update(robotUuid="app", startTime="", endTime=None)
        self.save()
        self.machine.update(status="idle")
        self.queue["dataList"] = [{"status": "waiting"}]
        self.clock += 30000
        self.assertEqual(actions.WebActions().tick()["state"], "waiting")
        self.client.retry_job.assert_not_called()
        self.queue["dataList"] = []
        self.clock += 30000
        self.assertEqual(actions.WebActions().tick()["state"], "accepted")
        self.client.retry_job.assert_called_once_with("run")
        self.assertIsNone(self.web.tick())

    def test_unstarted_timeout_rejects_unrelated_or_incomplete_evidence(self):
        self.waiting_timeout()
        for change in ({"jobUuid": "other"}, {"status": "running"}, {"robotUuid": None},
                       {"robotClientUuid": "other"}, {"remark": "执行超时"}, {"createTime": None},
                       {"createTime": "2025-01-01 08:00:01"}, {"startTime": self.job["triggerTime"]},
                       {"endTime": self.job["triggerTime"]}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.client.query_job.side_effect = lambda uid: {**self.detail, **change}
                self.web.handle("schedule", self.body("idle"))
        self.client.query_job.side_effect = lambda uid: self.detail
        self.record["job"] = dict(self.job, robotClientUuid="other")
        self.save()
        with self.assertRaises(ValueError):
            self.web.handle("schedule", self.body())
        self.record["job"] = self.job
        self.job["triggerTime"] = "invalid"
        self.save()
        with self.assertRaises(ValueError):
            self.web.handle("schedule", self.body())
        self.job.update(triggerTime=self.detail["createTime"], remark="执行失败")
        self.save()
        with self.assertRaises(ValueError):
            self.web.handle("schedule", self.body())
        self.assertFalse(self.history())
        self.client.retry_job.assert_not_called()

    def test_unstarted_timeout_checks_again_even_with_both_local_ids(self):
        self.waiting_timeout(complete=True)
        original = dict(self.detail)
        for change in ({"remark": "执行失败"}, {"createTime": "2025-01-01 08:00:02"},
                       {"robotUuid": "changed"}, {"status": "finish"}, {"startTime": self.job["triggerTime"]}):
            self.detail = dict(original)
            self.assertEqual(self.web.handle("schedule", self.body("idle"))["state"], "waiting")
            self.detail.update(change)
            self.assertEqual(self.web.tick()["state"], "skipped")
        self.client.retry_job.assert_not_called()

    def test_unstarted_batch_binds_each_original_and_blocks_duplicate_tickets(self):
        self.waiting_timeout()
        self.create_batch("retry", 2)
        self.assertEqual(len(self.history()), 2)
        self.clock += 600000
        self.web.tick()
        self.assertEqual(sorted(c.args[0] for c in self.client.retry_job.call_args_list), ["run-0", "run-1"])
        self.assertIsNone(self.web.tick())

    def test_unstarted_legacy_unknown_does_not_enable_another_retry(self):
        self.waiting_timeout(complete=True)
        self.web.handle("schedule", self.body("idle"))
        with closing(actions._connect()) as db, db:
            db.execute("UPDATE actions SET epoch='legacy', state='unknown'")
            db.execute("DELETE FROM retry_targets")
        with self.assertRaises(ValueError):
            self.web.handle("schedule", self.body())
        self.client.retry_job.assert_not_called()

    def test_unstarted_timeout_must_not_ignore_an_unrelated_idle_reference(self):
        self.waiting_timeout()
        self.machine["jobUuid"] = "unrelated"
        self.client.query_job.side_effect = lambda uid: dict(self.detail, jobUuid=uid)
        self.web.handle("schedule", self.body("idle"))
        self.assertEqual(self.web.tick()["state"], "waiting")
        self.client.retry_job.assert_not_called()
        self.assertTrue(actions.reserved_for_manual(dict(self.job, triggerTime="bad")))

    def test_unstarted_timeout_unknown_submission_remains_blocked(self):
        self.waiting_timeout()
        self.client.retry_job.side_effect = TimeoutError()
        self.assertEqual(self.web.handle("action", self.body())["state"], "unknown")
        self.job.update(robotUuid="app", startTime=None, endTime="")
        self.save()
        with self.assertRaises(ValueError):
            self.web.handle("schedule", self.body("idle"))
        self.client.retry_job.assert_called_once_with("run")

    def test_missing_timestamps_or_local_identity_conflict_do_not_book(self):
        self.partial_run("robotUuid")
        self.job.pop("startTime")
        self.save()
        with self.assertRaises(ValueError):
            self.web.handle("schedule", self.body("idle"))
        self.job["startTime"] = self.detail["startTime"]
        self.record["job"] = dict(self.job, robotClientUuid="other")
        self.save()
        with self.assertRaises(ValueError):
            self.web.handle("schedule", self.body("idle"))
        self.assertFalse(self.client.mock_calls)
        self.assertFalse(self.history())

    def test_partial_run_timed_retry_checks_live_execution_at_due_time(self):
        self.partial_run("robotClientUuid")
        self.web.handle("schedule", self.body())
        self.assertIsNone(self.web.tick())
        self.clock += 600000
        self.assertEqual(actions.WebActions().tick()["state"], "accepted")
        self.client.retry_job.assert_called_once_with("run")

    def test_partial_run_immediate_retry_rejects_change_during_lookup(self):
        self.partial_run("robotUuid")
        def changed(uid):
            self.record["handlingStatus"] = "resolved"
            self.save()
            return self.detail
        self.client.query_job.side_effect = changed
        with self.assertRaises(ValueError):
            self.web.handle("action", self.body())
        self.client.retry_job.assert_not_called()
        self.assertFalse(self.history())

    def test_partial_immediate_retry_timeout_does_not_repeat_after_identity_refresh(self):
        self.partial_run("robotUuid")
        self.client.retry_job.side_effect = TimeoutError("unknown")
        self.assertEqual(self.web.handle("action", self.body())["state"], "unknown")
        self.job.update(robotUuid="app")
        self.save()
        with self.assertRaises(ValueError):
            self.web.handle("schedule", self.body("idle"))
        self.client.retry_job.assert_called_once_with("run")

    def test_idle_reference_query_failure_waits_without_resubmission(self):
        self.machine["jobUuid"] = "previous"
        self.web.handle("schedule", self.body("idle"))
        self.client.query_job.side_effect = [self.detail, TimeoutError("secret")]
        self.assertEqual(self.web.tick()["state"], "waiting")
        self.clock += 86400001
        self.assertEqual(self.web.tick()["state"], "skipped")
        self.client.retry_job.assert_not_called()

    def test_idle_waits_for_empty_queue_and_uses_fresh_robot_state(self):
        self.machine["status"] = "running"
        self.web.handle("schedule", self.body("idle"))
        self.assertEqual(self.web.tick()["state"], "waiting")
        self.machine["status"] = "idle"
        for queue in ({"dataList": []}, {"dataList": [{}], "hasData":False}, {"hasData":True, "dataList":[]}):
            self.clock += 30000
            self.queue = queue
            self.assertEqual(self.web.tick()["state"], "waiting")
        self.client.retry_job.assert_not_called()
        self.queue = {"hasData":False, "dataList":[]}
        self.clock += 30000
        self.assertEqual(self.web.tick()["state"], "accepted")
        self.client.retry_job.assert_called_once_with("run")
        self.assertIsNone(actions.WebActions().tick())

    def test_overdue_or_offline_skipped_never_catch_up(self):
        self.web.handle("schedule", self.body())
        self.clock += 700000
        self.assertEqual(self.web.tick()["state"], "skipped")
        self.assertFalse(self.client.mock_calls)
        self.web.handle("schedule", self.body())
        self.machine["status"] = "offline"
        self.clock += 600000
        self.assertEqual(self.web.tick()["state"], "skipped")
        self.machine["status"] = "idle"
        self.assertIsNone(self.web.tick())
        self.client.retry_job.assert_not_called()

    def test_time_validation_and_absolute_retry_while_busy(self):
        for invalid in ({"delay":"0"}, {"delay":True}, {"delay":"1.5"}, {"delay":"525601"},
                        {"date":"2024-05-01","time":"00:00"}, {}):
            with self.assertRaises(ValueError):
                self.web.handle("schedule", {**self.body(), "time": invalid})
        date, time = datetime.fromtimestamp(self.clock / 1000 + 600).strftime("%Y-%m-%d %H:%M").split()
        self.machine["status"] = "running"
        self.web.handle("schedule", {**self.body(), "time":{"date":date,"time":time}})
        self.assertIsNone(self.web.tick())
        self.clock += 600000
        self.assertEqual(self.web.tick()["state"], "accepted")
        self.client.retry_job.assert_called_once_with("run")

    def test_timed_stop_skips_finished_then_only_stops_original(self):
        self.init("running")
        self.web.handle("schedule", self.body("stop"))
        self.detail["status"] = "finish"
        self.clock += 600000
        self.assertEqual(self.web.tick()["state"], "skipped")
        self.detail["status"] = "running"
        self.web.handle("schedule", self.body("stop"))
        self.clock += 600000
        self.assertEqual(self.web.tick()["state"], "accepted")
        stops = [c for c in self.client._post.call_args_list if c.args[0].endswith("/job/stop")]
        self.assertEqual(len(stops), 1)
        self.assertEqual(stops[0].args[1], {"jobUuid": "run"})

    def prepare_empty(self):
        self.init("finish")
        self.job.update(sceneInstUuid="scene", triggerTime="2025-01-01 07:59:59")
        self.partial_run("robotUuid")
        self.detail.pop("sceneInstUuid")
        self.detail["robotParams"] = {}
        self.task = dict(taskUuid="scene", createTime=self.job["triggerTime"], sourceType="period", sourceUuid="plan")
        self.client.iter_task_runs.return_value = [self.task]
        self.scoped_runs = [dict(self.detail)]
        self.plan = dict(scheduleUuid="plan", robotList=[{"robotUuid": "app", "supportParam": False}],
                         robotClientList=[{"uuid": "machine"}], createTime="2024-01-01 00:00:00",
                         updateTime="2024-06-02 10:00:00")

    def starts(self):
        return [c.args[1] for c in self.client._post.call_args_list if c.args[0].endswith("/job/start")]

    def test_again_partial_identity_verified_no_inputs_and_new_receipt(self):
        self.prepare_empty()
        body = self.body("again")
        self.assertEqual(self.web.handle("action", body)["state"], "accepted")
        self.assertEqual(self.starts(), [dict(accountName="unit", robotUuid="app", params=[],
                                              idempotentUuid=body["ticket"])])
        self.assertNotIn("robotUuid", json.loads((self.root / "run_records.json").read_text())[0])
        self.client.query_job.side_effect = lambda uid: dict(self.detail, jobUuid=uid,
            startTime=self.time_at(1), endTime=self.time_at(2))
        self.clock += 3000
        self.assertEqual(self.read_result()["status"], "运行成功")
        self.client.query_job.assert_called_with("new-job")
        self.client.retry_job.assert_not_called()

    def test_no_input_evidence_must_be_unambiguous_and_fresh(self):
        for target, change in (
            ("task", {"sourceType": "manual"}), ("task", {"taskUuid": "different"}),
            ("task", {"createTime": "2025-01-01 07:59:58"}), ("task", {"scheduleUuid": "another"}),
            ("plan", {"robotList": [{"robotUuid": "app", "supportParam": True}]}),
            ("plan", {"robotList": [{"robotUuid": "app", "supportParam": 0}]}),
            ("plan", {"robotList": [{"robotUuid": "app", "supportParam": False, "inputs": ["hidden"]}]}),
            ("plan", {"robotList": [{"robotUuid": "app", "supportParam": False}] * 2}),
            ("plan", {"robotClientList": [{"uuid": "another"}]}),
            ("plan", {"scheduleUuid": "other"}), ("plan", {"updateTime": "2025-01-01 08:00:01"}),
            ("detail", {"scheduleUuid": "another"}), ("detail", {"robotParams": None}),
            ("detail", {"params": ["***"]}), ("detail", {"inputParams": "unknown"}),
            ("detail", {"sourceUuid": "another"}), ("detail", {"sourceType": "manual"}),
        ):
            with self.subTest(target=target, change=change):
                self.prepare_empty()
                getattr(self, target).update(change)
                self.assertEqual(self.web.handle("action", self.body("again"))["state"], "skipped")
        self.prepare_empty()
        self.scoped_runs[0]["robotParams"] = {"inputs": [{"name": "conflict"}]}
        self.assertEqual(self.web.handle("action", self.body("again"))["state"], "skipped")
        self.prepare_empty()
        self.scoped_runs[0]["jobUuid"] = "another"
        self.assertEqual(self.web.handle("action", self.body("again"))["state"], "skipped")
        self.assertFalse(self.starts())
        self.client.retry_job.assert_not_called()

    def test_empty_needs_instance_and_explicit_inputs_cannot_override_identity_conflict(self):
        self.prepare_empty()
        self.job.pop("sceneInstUuid")
        self.job["scheduleUuid"] = "plan"
        self.save()
        self.assertEqual(self.web.handle("action", self.body("again"))["state"], "skipped")
        self.prepare_empty()
        self.detail.update(robotParams={"inputs": []}, taskUuid="changed")
        with self.assertRaises(actions.Rejected):
            self.web.handle("action", self.body("again"))
        self.prepare_empty()
        self.detail.update(robotParams={"inputs": []}, scheduleUuid="plan")
        self.web.handle("schedule", self.body("idle_again"))
        self.detail["scheduleUuid"] = "changed"
        self.assertEqual(actions.WebActions().tick()["state"], "skipped")
        self.assertFalse(self.starts())

    def prepare_older(self):
        self.prepare_empty()
        self.client.iter_task_runs.return_value = [dict(self.task, taskUuid="later", sourceType="manual")]
        self.candidates = [dict(scheduleUuid="plan", scheduleName=self.job["taskName"])]
        self.plugin = self.enterContext(patch.object(actions.web_connection, "patrol_client"))
        self.historical = self.plugin.return_value.__enter__.return_value.scheduled_instance
        original_task = dict(self.task)
        original_task.pop("sourceUuid")
        self.historical.return_value = (original_task, dict(self.job))

    def test_original_instance_checked_after_another_manual_run(self):
        self.prepare_older()
        self.web.link = Mock()
        with patch.object(actions, "load_settings", return_value={"yingdao_connection": "fallback"}):
            self.web.handle("schedule", self.body("idle_again"))
            self.queue["dataList"] = [{"status": "created"}]
            self.assertEqual(self.web.tick()["state"], "waiting")
            self.plugin.assert_not_called()
            self.queue["dataList"] = []
            self.clock += 30000
            self.assertEqual(self.web.tick()["state"], "accepted")
        self.plugin.assert_called_once_with({"yingdao_connection": "plugin"}, None, self.web.link)
        self.historical.assert_called_once_with("2025-01-01 07:59:58", "2025-01-01 08:00:00",
                                                "plan", "scene", "run")
        self.assertEqual(len(self.starts()), 1)
        self.client.retry_job.assert_not_called()

    def test_history_does_not_use_another_run_or_bypass_disabled_plugin(self):
        self.prepare_older()
        self.assertEqual(self.web.handle("action", self.body("again"))["state"], "skipped")
        self.plugin.assert_not_called()
        task, run = self.historical.return_value
        with patch.object(actions, "load_settings", return_value={"yingdao_connection": "plugin"}):
            for pair in (None, (dict(task, sourceType="manual"), run), (dict(task, taskUuid="later"), run),
                         (dict(task, scheduleUuid="other"), run), (task, dict(run, jobUuid="later")),
                         (task, dict(run, triggerTime="2025-01-01 08:00:00")), (task, dict(run, sourceType="manual")),
                         (task, dict(run, inputs=["hidden"])), (task, dict(run, scheduleUuid="other")),
                         (task, dict(run, robotClientUuid="other")), (task, dict(run, sceneInstUuid="later"))):
                self.historical.return_value = pair
                self.assertEqual(self.web.handle("action", self.body("again"))["state"], "skipped")
            self.historical.side_effect = RuntimeError("private")
            result = self.web.handle("action", self.body("again"))
            self.assertEqual(result["state"], "skipped")
            self.assertNotIn("private", str(result))
            self.historical.reset_mock()
            self.candidates.append(dict(self.candidates[0], scheduleUuid="duplicate"))
            self.assertEqual(self.web.handle("action", self.body("again"))["state"], "skipped")
            self.historical.assert_not_called()
        self.assertFalse(self.starts())

    def test_connection_change_before_submit_invalidates_plugin_proof(self):
        self.prepare_older()
        with patch.object(actions, "load_settings", side_effect=[{"yingdao_connection": "plugin"},
                                                               {"yingdao_connection": "key"}]):
            self.assertEqual(self.web.handle("action", self.body("again"))["state"], "skipped")
        self.assertFalse(self.starts())

    def test_again_wait_timeout_must_match_original_machine(self):
        self.waiting_timeout()
        self.record["job"] = dict(self.job, robotClientUuid="other")
        self.save()
        with self.assertRaises(actions.Rejected):
            self.web.handle("schedule", self.body("idle_again"))
        self.assertFalse(self.starts())

    def test_again_timed_partial_stopped_and_identity_conflict(self):
        self.init("stopped")
        self.partial_run("robotUuid", "robotClientUuid")
        self.web.handle("schedule", self.body("again"))
        self.assertIsNone(self.web.tick())
        self.detail["robotUuid"] = "other"
        self.clock += 600000
        self.assertEqual(self.web.tick()["state"], "skipped")
        self.detail["robotUuid"] = "app"
        self.web.handle("schedule", self.body("again"))
        self.clock += 600000
        self.assertEqual(actions.WebActions().tick()["state"], "accepted")
        self.assertEqual(len(self.starts()), 1)
        self.client.retry_job.assert_not_called()

    def test_idle_again_waits_through_restart_and_uses_receipt_for_duplicate_guard(self):
        self.prepare_empty()
        with self.assertRaises(ValueError):
            self.web.handle("action", self.body("idle_again"))
        body = self.body("idle_again")
        body.pop("time")
        self.assertEqual(self.web.handle("schedule", body)["state"], "waiting")
        self.machine["status"] = "running"
        self.assertEqual(actions.WebActions().tick()["state"], "waiting")
        self.machine["status"] = "idle"
        self.queue["dataList"] = [{"status": "waiting"}]
        self.clock += 120000
        self.assertEqual(self.web.tick()["state"], "waiting")
        self.assertFalse(self.starts())
        self.queue["dataList"] = []
        self.clock += 30000
        self.assertEqual(self.web.tick()["state"], "accepted")
        self.assertEqual(len(self.starts()), 1)
        self.assertIsNone(actions.WebActions().tick())
        self.client.retry_job.assert_not_called()
        with self.assertRaises(ValueError):
            self.web.handle("action", self.body("again"))
        self.clock += 90001
        self.assertEqual(self.web.handle("schedule", self.body("idle_again"))["state"], "waiting")

    def test_idle_again_does_not_submit_cancelled_expired_or_changed_sources(self):
        self.prepare_empty()
        body = self.body("idle_again")
        self.web.handle("schedule", body)
        self.web.handle("cancel-schedule", body)
        self.assertIsNone(self.web.tick())
        self.web.handle("schedule", self.body("idle_again"))
        self.clock += 86400001
        self.assertEqual(self.web.tick()["state"], "skipped")
        self.web.handle("schedule", self.body("idle_again"))
        self.job["sceneInstUuid"] = "another"
        self.save()
        self.assertEqual(self.web.tick()["state"], "skipped")
        self.assertFalse(self.starts())

    def test_idle_again_same_machine_does_not_double_start_or_resend_unknown(self):
        self.partial_run("robotUuid")
        self.create_batch("idle_again", 2)
        def unknown(path, body, **kwargs):
            if path.endswith("/job/start"):
                raise TimeoutError("private")
            return self.endpoint(path, body, **kwargs)
        self.client._post.side_effect = unknown
        self.web.tick()
        self.assertEqual(sorted(i["state"] for i in self.history()), ["unknown", "waiting"])
        self.assertIsNone(actions.WebActions().tick())
        self.assertEqual(len(self.starts()), 1)
        self.client.retry_job.assert_not_called()

    def test_repeat_reuses_confirmed_input_only_without_mutating_anomaly(self):
        body = self.body("again")
        self.web.handle("schedule", body)
        self.clock += 600000
        self.assertEqual(self.web.tick()["state"], "accepted")
        self.client._post.assert_called_with("/oapi/dispatch/v2/job/start",
            {"accountName": "unit", "robotUuid": "app", "params": self.detail["robotParams"]["inputs"],
             "idempotentUuid": body["ticket"]})
        self.assertNotIn("value-only", str(self.history()))
        self.assertNotIn("value-only".encode(), (self.root / actions._DB).read_bytes())
        self.assertEqual(storage.read_ndjson("anomalies.ndjson"), [self.record])
        self.client.retry_job.assert_not_called()

    def test_missing_or_file_inputs_cannot_be_replayed(self):
        for params in ({}, None, {"inputs":[{"name":"a","type":"file","value":"some-path"}]}):
            self.detail["robotParams"] = params
            self.assertEqual(self.web.handle("action", self.body("again"))["state"], "skipped")
        self.assertFalse(any(c.args[0].endswith("/job/start") for c in self.client._post.call_args_list))

    def test_timeout_unknown_and_crash_no_replay(self):
        self.client.retry_job.side_effect = TimeoutError("sensitive")
        result = self.web.handle("action", self.body())
        self.assertEqual(result["state"], "unknown")
        self.assertNotIn("sensitive", str(self.history()))
        self.assertIsNone(actions.WebActions().tick())
        with self.assertRaises(ValueError):
            self.web.handle("action", self.body())
        with closing(actions._connect()) as db, db:
            db.execute("UPDATE actions SET state='sending'")
        self.assertIsNone(actions.WebActions().tick())
        self.assertEqual(self.history()[0]["state"], "unknown")
        self.client.retry_job.assert_called_once()

    def test_analysis_does_not_submit_or_expose_credentials(self):
        self.assertIn("已保存", self.web.handle("analyze", self.body())["message"])
        self.assertNotIn("private", str(self.model.call_args))
        self.assertEqual(storage.read_ndjson("anomalies.ndjson")[0]["aiState"], "done")
        self.assertFalse(self.client.mock_calls)

    def test_loop_exclusion_and_late_ai_result(self):
        self.job["taskName"] = "10min_unit"
        self.save()
        with self.assertRaises(ValueError):
            self.web.handle("analyze", self.body())
        self.model.assert_not_called()
        self.init()

        def intervene(*args):
            self.record["handlingStatus"] = "ignored"
            self.save()
            return {"summary":"test"}

        self.model.side_effect = intervene
        with self.assertRaises(ValueError):
            self.web.handle("analyze", self.body())
        self.assertNotIn("analysis", storage.read_ndjson("anomalies.ndjson")[0])

    def test_retry_cannot_change_identity_between_query_and_submission(self):
        other = Mock()

        def switch_identity(uid):
            # A newly constructed client now belongs to another account.
            retry.YingdaoClient = lambda: other
            return dict(self.detail)

        self.client.query_job.side_effect = switch_identity
        self.assertEqual(self.web.handle("action", self.body())["state"], "accepted")
        self.client.retry_job.assert_called_once_with("run")
        self.assertFalse(other.mock_calls)

    def create_batch(self, kind, count):
        jobs = [dict(self.job, jobUuid=f"run-{index}") for index in range(count)]
        records = [{"job": job, "needsAttention": True} for job in jobs]
        (self.root / "run_records.json").write_text(json.dumps(jobs))
        (self.root / "anomalies.ndjson").write_text("\n".join(json.dumps(r) for r in records))
        self.client.query_job.side_effect = lambda uid: dict(self.detail, jobUuid=uid)
        for i in range(count):
            self.web.handle("schedule", {**self.body(kind), "id": jobs[i]["jobUuid"],
                                        "revision": row_revision(jobs[i], records[i])})

    def test_tick_bounded_batch_uses_each_ticket_once(self):
        self.create_batch("retry", 6)
        self.clock += 600000
        self.web.tick()
        self.assertEqual(self.client.retry_job.call_count, 5)
        self.web.tick()
        self.web.tick()
        calls = self.client.retry_job.call_args_list
        self.assertEqual(len(calls), 6)
        self.assertEqual(len({call.args[0] for call in calls}), 6)

    def test_idle_retries_do_not_trust_stale_queue_on_same_machine(self):
        self.create_batch("idle", 3)
        self.web.tick()
        self.assertEqual(self.client.retry_job.call_count, 1)
        self.assertEqual(sum(i["state"] == "waiting" for i in self.history()), 2)
        self.assertIsNone(self.web.tick())

    def test_queue_yields_after_slow_request(self):
        self.create_batch("retry", 3)
        self.clock += 600000
        with patch.object(actions, "monotonic", side_effect=[0, 0, 13]):
            self.web.tick()
        self.assertEqual(self.client.retry_job.call_count, 1)
