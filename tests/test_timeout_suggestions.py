from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from rpa_monitor import storage, timeout_batch, timeout_suggestions as suggestions
from rpa_monitor import timeout_cache
from rpa_monitor.plan_timeout import LoginExpired
from rpa_monitor.timeout_batch import (
    Change, Target, check_undo, config_hash, desired_value, execute_batch, read_ledger, read_value,
    slot_targets, undo_changes,
)
from rpa_monitor.timeout_suggestions import CST, HistoryScan, Stopped, Suggestion, verified_samples
from test_plan_timeout import fixture


NOW = datetime(2026, 11, 24, 12, tzinfo=CST)


def evidence(index=0, *, days=5, plan_id="test-plan"):
    triggered = NOW - timedelta(days=days, minutes=index * 30)
    scene = f"scene-{plan_id}-{days}-{index}"
    task = {"taskUuid": scene, "sourceUuid": plan_id, "sourceType": "period",
            "status": "finish", "remark": "", "executeScope": "any", "createTime": triggered.isoformat()}
    detail = {"sceneInstUuid": scene, "status": "finish", "remark": "", "children": []}
    jobs = {}
    for app, wait, run in (("test-app", 2, 15), ("other", 18, 6)):
        uid = scene + app
        detail["children"].append({"jobUuid": uid, "robotUuid": app})
        jobs[uid] = {"jobUuid": uid, "robotUuid": app, "status": "finish",
                     "startTime": (triggered + timedelta(minutes=wait)).isoformat(),
                     "endTime": (triggered + timedelta(minutes=wait + run)).isoformat()}
    return task, detail, jobs


class SuggestionsTests(unittest.TestCase):
    def test_timeout_stop_and_retry_evidence_cannot_be_overridden_by_a_finish(self):
        for state, label in [("waitTimeout", "等待超时"), ("run_timeout", "执行超时"),
                             ("timeout", "超时"), ("cancelled", "已停止"), ("running", "尚未结束")]:
            with self.subTest(state=state):
                task, detail, jobs = evidence()
                rows, why = verified_samples({**task, "status": state}, detail, jobs, fixture(), set())
                self.assertEqual(rows, [])
                self.assertIn(label, why)
                detail["children"][0]["status"] = "finish"
                child = {**detail["children"][0], "jobStatus": state}
                del child["status"]
                projected = suggestions.detail_evidence(detail, task["taskUuid"], [child])
                rows, why = verified_samples(task, projected, jobs, fixture(), set())
                self.assertEqual(rows, [])
                self.assertIn(label, why)
        task, detail, jobs = evidence()
        for marker in ({"retryList": [{"jobUuid": "retry"}]}, {"followSceneInstUuid": "prior"}):
            projected = suggestions.detail_evidence({**detail, **marker})
            self.assertIn("重试", verified_samples(task, projected, jobs, fixture(), set())[1])
        self.assertFalse(suggestions._has_retry({"retryList": "[]", "followSceneInstUuid": None}))

    def test_profile_refits_only_on_earlier_completed_samples(self):
        rows = []
        for index, minutes in enumerate([10] * 8 + [15, 60]):
            start = NOW - timedelta(days=10 - index)
            rows.append(suggestions.Sample(str(index), str(index), start, start, start + timedelta(minutes=minutes)))
        suggestion = Suggestion(78, list(reversed(rows)), 30, "", {"排除：任务超时": 1})
        report = "\n".join(suggestions.profile_lines(suggestion, wait=False))
        self.assertIn("前期 8 条算得 15 分钟", report)
        self.assertIn("检验 2 条，超限 1 条", report)
        self.assertIn("不足 20 条", report)
        self.assertIn("可能低估", report)
        self.assertEqual(suggestion.samples, list(reversed(rows)))
        self.assertIn("前期 8 条算得 20 分钟", suggestions.profile_lines(suggestion, wait=True)[-1])

    def test_profile_rejects_overlapping_or_simultaneous_training_samples(self):
        rows = []
        for index in range(6):
            start = NOW + timedelta(minutes=index)
            rows.append(suggestions.Sample(str(index), str(index), start, start, start + timedelta(minutes=2)))
        suggestion = Suggestion(7, rows, 30, "", {})
        self.assertIn("独立样本不足", suggestions.profile_lines(suggestion, wait=False)[-1])
        suggestion.samples = [rows[0]] * 6
        self.assertIn("独立样本不足", suggestions.profile_lines(suggestion, wait=False)[-1])
        suggestion.samples = rows[:5]
        self.assertIn("回测未开展", suggestions.profile_lines(suggestion, wait=False)[-1])
        suggestion.samples = []
        self.assertIn("无合格样本", suggestions.profile_lines(suggestion, wait=False)[0])

    def test_backtest_waits_for_all_applications_before_using_an_earlier_trigger(self):
        rows = []
        for index in range(6):
            start = NOW + timedelta(hours=index)
            rows.append(suggestions.Sample(str(index), str(index), start, start, start + timedelta(minutes=1)))
        self.assertEqual(suggestions.backtest(rows, wait=True).trained, 5)
        delayed = rows[4]
        finished = rows[5].triggered + timedelta(minutes=10)
        rows[4] = suggestions.Sample(delayed.scene, delayed.job, delayed.triggered, delayed.start,
                                     delayed.end, int(finished.timestamp() * 1000))
        self.assertIsNone(suggestions.backtest(rows, wait=True))
        self.assertIsNone(suggestions.backtest(rows, wait=False))

    def test_profile_and_ai_use_whole_distribution_with_bounded_sample_details(self):
        rows = []
        for index in range(200):
            start = NOW - timedelta(hours=index)
            rows.append(suggestions.Sample("secret-scene", f"job-{index}", start, start,
                                           start + timedelta(minutes=index + 1)))
        suggestion = Suggestion(260, rows, 30, "", {})
        with patch.object(suggestions, "complete_structured", return_value=(
                {"action": "adopt", "minutes": 0, "reason": "按公式"}, "stub")) as ai:
            self.assertEqual(suggestions.analyze("计划", "执行", suggestion), (260, "按公式"))
        prompt = ai.call_args.args[0]
        self.assertNotIn("secret-scene", prompt)
        evidence_payload = json.loads(prompt.rsplit("\n证据：", 1)[1])
        self.assertEqual(evidence_payload["合格样本总数"], 200)
        self.assertEqual(len(evidence_payload["样本"]), 120)
        self.assertIn("P95 190.00", evidence_payload["全量统计与回测"][0])
        self.assertIn("中位 100.50", evidence_payload["全量统计与回测"][0])

    def test_ai_review_is_distinct_from_invalid_output(self):
        suggestion = Suggestion(20, [], 30, "", {})
        review = {"action": "review", "minutes": 0, "reason": "请核对月初耗时"}
        with patch.object(suggestions, "complete_structured", return_value=(review, "stub")) as ai:
            self.assertEqual(suggestions.analyze("计划", "执行", suggestion), (None, "人工复核：请核对月初耗时"))
            for output in (None, {**review, "minutes": 2}, {**review, "action": "other"},
                           {**review, "reason": " "}, {**review, "action": "adopt", "minutes": False},
                           {**review, "action": "increase", "minutes": 15}):
                with self.subTest(output=output):
                    ai.return_value = (output, "stub")
                    value, note = suggestions.analyze("计划", "执行", suggestion)
                    self.assertIsNone(value)
                    self.assertTrue(note.startswith("AI 输出无效"))

    def test_request_batches_continue_without_clearing_cursor_or_waiting_for_click(self):
        stop = Mock()
        stop.wait.return_value = False
        pause = Mock()
        budget = suggestions.RequestBudget(stop, maximum=2, pause_between_batches=pause)
        for _ in range(5):
            budget()
        self.assertEqual(pause.call_count, 2)
        self.assertEqual(budget.remaining, 1)
        self.assertEqual(sum(call.args == (3,) for call in stop.wait.call_args_list), 2)

    def test_reauth_resumes_partial_list_and_reuses_completed_application_pages(self):
        client, previous, renewed = Mock(), Mock(), Mock()
        client.list_jobs.return_value = []
        previous.iter_application_history.return_value = []
        previous.iter_task_history.side_effect = LoginExpired
        renewed.iter_task_history.return_value = [{"taskUuid": "scene", "status": "finish"}]
        with patch.object(suggestions, "configuration_windows", return_value={}), \
             patch.object(suggestions, "_local_retry_ids", return_value=set()):
            scan = HistoryScan(client, previous, {}, NOW, lambda: None, lambda _: None)
        begin = NOW - timedelta(days=1)
        with self.assertRaises(LoginExpired):
            scan._history_slice(begin, NOW, True)
        scan.bind_session(renewed, lambda: None)
        _, tasks, _ = scan._history_slice(begin, NOW, True)
        self.assertEqual([row["taskUuid"] for row in tasks], ["scene"])
        client.list_jobs.assert_called_once()
        renewed.iter_application_history.assert_not_called()

    def test_task_list_is_grouped_by_plan_and_all_batches_run_in_one_scan(self):
        a, b = fixture(), {**fixture(), "scheduleUuid": "other-plan"}
        targets = {Target(a["scheduleUuid"]), Target(b["scheduleUuid"])}
        tasks = [evidence(i, days=1, plan_id=uid)[0] for i in range(21)
                 for uid in (a["scheduleUuid"], b["scheduleUuid"])]
        boundaries = Mock()
        with patch.object(suggestions, "configuration_windows", return_value={}), \
             patch.object(suggestions, "_local_retry_ids", return_value=set()):
            scan = HistoryScan(Mock(), Mock(), {a["scheduleUuid"]: a, b["scheduleUuid"]: b},
                               NOW, lambda: None, boundaries)
        scan._history_slice = Mock(return_value=({}, tasks, {}))
        scan._task = Mock()
        scan.scan(0, 3, targets)
        self.assertEqual(scan._task.call_count, 42)
        self.assertEqual(len(scan.seen), 42)
        self.assertIn("批次 2/2", " ".join(call.args[0] for call in boundaries.call_args_list))
        self.assertEqual([call.args[1]["scheduleUuid"] for call in scan._task.call_args_list],
                         [a["scheduleUuid"]] * 21 + [b["scheduleUuid"]] * 21)

    def test_request_limit_pauses_before_marking_next_task_seen_and_can_resume(self):
        plan = fixture()
        uid = plan["scheduleUuid"]
        target = Target(uid)
        task, detail, jobs = evidence(days=1)
        session = Mock()
        session.read_task_instance.return_value = detail
        with patch.object(suggestions, "configuration_windows", return_value={
                uid: suggestions.ConfigWindow(NOW - timedelta(days=100), False)}), \
             patch.object(suggestions, "_local_retry_ids", return_value=set()):
            scan = HistoryScan(Mock(), session, {uid: plan}, NOW, lambda: None, lambda _: None)
        scan._history_slice = Mock(side_effect=lambda low, high, _: (jobs, [task], {}))
        def no_requests_left():
            raise suggestions.RequestLimit("pause")
        scan.budget = no_requests_left
        with self.assertRaises(suggestions.RequestLimit):
            scan.scan(0, 3, {target})
        self.assertNotIn(task["taskUuid"], scan.seen)
        scan.budget = lambda: None
        scan.scan(0, 3, {target})
        scan.scan(0, 3, {target})
        self.assertEqual(len(scan.samples[target]), 1)
        session.read_task_instance.assert_called_once()

    def test_history_read_error_identifies_the_failing_source(self):
        client = Mock()
        client.list_jobs.side_effect = RuntimeError("private response")
        with patch.object(suggestions, "configuration_windows", return_value={}), \
             patch.object(suggestions, "_local_retry_ids", return_value=set()):
            scan = HistoryScan(client, Mock(), {}, NOW, lambda: None, lambda _: None)
        with self.assertRaisesRegex(suggestions.HistoryReadError, "应用运行列表读取失败") as error:
            scan._history_slice(NOW - timedelta(days=1), NOW, True)
        self.assertNotIn("private response", str(error.exception))

    def test_task_association_and_retry_excludes_entire_trigger(self):
        task, detail, jobs = evidence()
        rows, reason = verified_samples(task, detail, jobs, fixture(), set())
        self.assertEqual(len(rows), 2, reason)
        self.assertEqual(verified_samples(task, detail, jobs, fixture(), {next(iter(jobs))})[0], [])
        detail["remark"] = "重试-运行结束"
        self.assertIn("任务级重试", verified_samples(task, detail, jobs, fixture(), set())[1])
        detail["remark"] = ""
        detail["sceneInstUuid"] = "other"
        self.assertIn("身份", verified_samples(task, detail, jobs, fixture(), set())[1])

    def test_app_from_other_plan_is_not_counted(self):
        task, detail, jobs = evidence()
        jobs[next(iter(jobs))]["scheduleUuid"] = "different"
        self.assertIn("有歧义", verified_samples(task, detail, jobs, fixture(), set())[1])

    def test_missing_job_proof_not_single_success_even_with_one_dispatch(self):
        task, detail, jobs = evidence()
        detail["children"] = [{"robotUuid": "test-app", "dispatchCount": 1, "status": "finish"}]
        self.assertIn("待核实", verified_samples(task, detail, jobs, fixture(), set())[1])

    def test_window_extension_counts_all_and_wait_deduplicates(self):
        plan = fixture()
        task_data = [evidence(i) for i in range(3)] + [evidence(i, days=45) for i in range(4)]
        task_data.append(evidence(days=5, plan_id="other-plan-with-same-app"))
        by_scene = {task["taskUuid"]: detail for task, detail, _ in task_data}
        def list_in_range(begin, end):
            return [(task, jobs) for task, _, jobs in task_data
                    if suggestions.moment(begin) <= suggestions.moment(task["createTime"]) <= suggestions.moment(end)]
        client = Mock()
        client.list_jobs.side_effect = lambda begin, end, **_: [
            job for _, jobs in list_in_range(begin, end) for job in jobs.values()]
        session = Mock()
        session.iter_task_history.side_effect = lambda begin, end, _: [task for task, _ in list_in_range(begin, end)]
        session.iter_application_history.side_effect = lambda begin, end, _: [
            {"jobUuid": uid, "sceneInstUuid": task["taskUuid"], "robotUuid": job["robotUuid"],
             "jobStatus": "finish"} for task, jobs in list_in_range(begin, end) for uid, job in jobs.items()]
        session.read_task_instance.side_effect = by_scene.__getitem__
        wait, run = Target(plan["scheduleUuid"]), Target(plan["scheduleUuid"], "test-app")
        with patch.object(suggestions, "configuration_windows", return_value={
                wait.plan_id: suggestions.ConfigWindow(NOW - timedelta(days=100), False)}), \
             patch.object(suggestions, "_local_retry_ids", return_value=set()):
            scan = HistoryScan(client, session, {wait.plan_id: plan}, NOW, lambda: None, lambda _: None)
        scan.scan(0, 30, {wait, run})
        self.assertEqual(len(scan.result(wait, 30).samples), 3)
        for target in (wait, run):
            for sample in scan.samples[target]:
                last_finish = sample.triggered + timedelta(minutes=24)
                self.assertEqual(sample.verified_at, int(last_finish.timestamp() * 1000))
        self.assertIsNone(scan.result(run, 30).value)
        scan.scan(30, 90, {wait, run})
        self.assertEqual(len(scan.result(wait, 90).samples), 7)
        self.assertEqual(scan.result(wait, 90).value, 15)
        self.assertEqual(scan.result(run, 90).value, 20)
        client.iter_task_runs.assert_not_called()

    def test_native_detail_joins_console_history_without_embedded_jobs(self):
        task, _, jobs = evidence()
        children = [{"jobUuid": uid, "robotUuid": job["robotUuid"], "status": "finish"}
                    for uid, job in jobs.items()]
        detail = suggestions.detail_evidence({"hasJob": True, "remark": None}, task["taskUuid"], children)
        self.assertEqual(len(verified_samples(task, detail, jobs, fixture(), set())[0]), 2)
        children[0]["remark"] = "重试"
        detail = suggestions.detail_evidence({"hasJob": True, "remark": None}, task["taskUuid"], children)
        self.assertIn("重试", verified_samples(task, detail, jobs, fixture(), set())[1])

    def test_configuration_window_requires_evidence_and_uses_observed_change(self):
        plan = fixture()
        plan["createTime"] = (NOW - timedelta(days=20)).isoformat()
        plan["updateTime"] = (NOW - timedelta(days=10)).isoformat()
        uid = plan["scheduleUuid"]
        with TemporaryDirectory() as tmp, patch.object(suggestions, "DATA_DIR", Path(tmp)), \
             patch.object(storage, "DATA_DIR", Path(tmp)), patch.object(storage, "ensure_layout"):
            updated = NOW - timedelta(days=10)
            self.assertEqual(suggestions.configuration_windows({uid: plan}, NOW)[uid].since, updated)
            later = NOW + timedelta(days=1)
            self.assertEqual(suggestions.configuration_windows({uid: plan}, later)[uid].since, updated)
            plan["robots"][0]["settings"]["inputs"][0]["value"] = "different"
            self.assertEqual(suggestions.configuration_windows({uid: plan}, later)[uid].since, later)
            self.assertNotIn("different", (Path(tmp) / suggestions.OBSERVATIONS).read_text("utf-8"))

    def test_rename_and_timeout_edit_keep_the_established_window(self):
        plan = fixture()
        previous = NOW - timedelta(days=5)
        plan["createTime"] = plan["updateTime"] = previous.isoformat()
        uid = plan["scheduleUuid"]
        with TemporaryDirectory() as tmp, patch.object(suggestions, "DATA_DIR", Path(tmp)), \
             patch.object(storage, "DATA_DIR", Path(tmp)), patch.object(storage, "ensure_layout"):
            self.assertEqual(suggestions.configuration_windows({uid: plan}, NOW)[uid].since, previous)
            plan["name"] = "新名称"
            plan["waitTimeoutSettings"]["waitTimeoutMin"] = 30
            plan["updateTime"] = NOW.isoformat()
            self.assertEqual(suggestions.configuration_windows({uid: plan}, NOW)[uid].since, previous)

    def test_budget_checks_cancel_before_request(self):
        stopped = Event()
        stopped.set()
        with self.assertRaises(Stopped):
            suggestions.RequestBudget(stopped)()

    def test_ai_refuses_lower_value_and_omits_sensitive_name_fragment(self):
        sample = Suggestion(20, [], 30, "", {})
        with patch.object(suggestions, "complete_structured", return_value=(
                {"action": "increase", "minutes": 10, "reason": "请复核"}, "stub")) as ai:
            picked, reason = suggestions.analyze("计划 key=123 password=hidden", "执行", sample)
        self.assertIsNone(picked)
        self.assertIn("人工复核", reason)
        self.assertNotIn("hidden", ai.call_args.args[0])
        self.assertTrue(ai.call_args.kwargs["tools_disabled"])

    def test_prompt_and_history_cache_survive_a_new_reader(self):
        with TemporaryDirectory() as tmp, patch.object(timeout_cache, "DATA_DIR", Path(tmp)), \
             patch.object(storage, "DATA_DIR", Path(tmp)), patch.object(timeout_cache, "scope", return_value="synthetic"):
            timeout_cache.save_prompt("\n请重点看超长样本\n")
            self.assertEqual(timeout_cache.custom_prompt(), "请重点看超长样本")
            timeout_cache.EvidenceCache().put("window", "slice", [{"job": {"status": "finish"}}, [], {}])
            self.assertEqual(timeout_cache.EvidenceCache().get("window", "slice", 86400)[0],
                             {"job": {"status": "finish"}})
            with patch.object(timeout_cache, "scope", return_value="different"):
                self.assertIsNone(timeout_cache.EvidenceCache().get("window", "slice", 86400))
        result = Suggestion(20, [], 30, "", {})
        with patch.object(suggestions, "complete_structured", return_value=(
                {"action": "adopt", "minutes": 0, "reason": "测试"}, "stub")) as ai:
            suggestions.analyze("计划", "执行", result, prompt_text="请重点看超长样本")
        self.assertIn("请重点看超长样本", ai.call_args.args[0])
        self.assertIn("上述约束优先", ai.call_args.args[0])


class ResumeTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for module in (timeout_cache, storage, suggestions):
            self.enterContext(patch.object(module, "DATA_DIR", Path(directory.name)))
        self.enterContext(patch.object(timeout_cache, "scope", return_value="offline-test"))
        self.enterContext(patch.object(suggestions, "_local_retry_ids", return_value=set()))
        self.plan = fixture()
        self.plan["updateTime"] = self.plan["createTime"] = (NOW - timedelta(days=100)).isoformat()
        self.plans = {"test-plan": self.plan}
        self.target = Target("test-plan", "test-app")
        self.wait = Target("test-plan")
        self.fields = {self.wait: "最大等待时间", self.target: "执行"}
        self.rows = [evidence(i, days=2) for i in range(6)] + [evidence(0, days=47)]
        self.details = {task["taskUuid"]: detail for task, detail, _ in self.rows}

    def scan(self, now=NOW):
        session = Mock()
        session.read_task_instance.side_effect = self.details.__getitem__
        scan = HistoryScan(Mock(), session, self.plans, now, lambda: None, Mock(),
                           disk=timeout_cache.EvidenceCache())
        def window(low, high, include):
            rows = [(task, jobs) for task, _, jobs in self.rows
                    if low <= suggestions.moment(task["createTime"]) <= high]
            return {uid: job for _, jobs in rows for uid, job in jobs.items()}, [t for t, _ in rows], {}
        scan._history_slice = Mock(side_effect=window)
        return scan

    def test_job_list_survives_console_failure_but_never_replaces_it(self):
        first = HistoryScan(Mock(), Mock(), self.plans, NOW, lambda: None, Mock(),
                            disk=timeout_cache.EvidenceCache())
        first.client.list_jobs.return_value = [
            {"jobUuid": "j", "status": "finish", "unexpected": "do-not-save"}]
        first.session.iter_application_history.side_effect = LoginExpired()
        low, high = NOW - timedelta(days=7), NOW - timedelta(days=2)
        with self.assertRaises(LoginExpired):
            first._history_slice(low, high, True)
        second = HistoryScan(Mock(), Mock(), self.plans, NOW, lambda: None, Mock(),
                             disk=timeout_cache.EvidenceCache())
        second.session.iter_application_history.return_value = []
        second.session.iter_task_history.return_value = []
        jobs, tasks, _ = second._history_slice(low, high, True)
        second.client.list_jobs.assert_not_called()
        second.session.iter_application_history.assert_called_once()
        second.session.iter_task_history.assert_called_once()
        self.assertEqual(jobs, {"j": {"status": "finish", "firstFailure": False}})
        self.assertEqual(tasks, [])

    def test_failed_list_cannot_publish_a_partial_page_and_rate_wait_can_stop(self):
        disk, client = timeout_cache.EvidenceCache(), Mock()
        budget = suggestions.RequestBudget(Event())
        client.list_jobs.side_effect = RuntimeError("network")
        with self.assertRaises(RuntimeError), patch.object(disk, "put") as save:
            suggestions.job_window(client, NOW - timedelta(days=1), NOW, NOW, disk, budget, Mock(), Mock())
        save.assert_not_called()
        budget.stopped.set()
        with self.assertRaises(Stopped):
            suggestions.wait_for_read(budget, Mock(), "30", 0)
        with self.assertRaises(suggestions.ConsoleReadError):
            suggestions.wait_for_read(budget, Mock(), "360", 1, source="影刀控制台", transient=True)

    def test_inventory_does_not_turn_a_platform_outage_into_missing_plans(self):
        session = Mock()
        session.iter_plans.return_value = [({"uuid": "test-plan", "name": self.plan["name"]}, False)]
        for failure in (suggestions.ConsoleRateLimited(), suggestions.ConsoleReadError(503, transient=True)):
            session.read.side_effect = failure
            with self.assertRaises(type(failure)):
                suggestions.read_plans(session, Mock(), Mock())

    def test_resume_new_reader_deduplicates_inside_slice_and_reuses_complete_result(self):
        first = self.scan()
        def interrupted(sid):
            if len(first.seen) == 3:
                raise LoginExpired()
            return self.details[sid]
        first.session.read_task_instance.side_effect = interrupted
        with self.assertRaises(LoginExpired):
            suggestions.collect_history(first, self.fields, Mock())
        self.assertEqual(len(first.seen), 3)
        fresh = self.scan(NOW + timedelta(minutes=8))
        fields = dict(reversed(list(self.fields.items())))
        windows = suggestions.collect_history(fresh, fields, Mock())
        self.assertEqual(fresh.now, NOW)
        self.assertEqual(windows, {self.wait: 30, self.target: 30})
        self.assertEqual(fresh.session.read_task_instance.call_count, 3)
        self.assertEqual(len(fresh.seen), 6)
        self.assertEqual(fresh.result(self.wait, 30).value, 15)
        self.assertEqual(fresh.result(self.target, 30).value, 20)
        restored = self.scan(NOW + timedelta(hours=1))
        self.assertEqual(suggestions.collect_history(restored, fields, Mock()), windows)
        restored._history_slice.assert_not_called()
        self.assertEqual(restored.samples, fresh.samples)
        restored.finish_checkpoint()
        again = self.scan(NOW + timedelta(hours=2))
        again.resume(self.fields)
        self.assertFalse(again.seen)

    def test_wait_only_checkpoint_rechecks_other_jobs_and_rejects_duplicate_samples(self):
        first = self.scan()
        fields = {self.wait: "最大等待时间"}
        suggestions.collect_history(first, fields, Mock())
        data = first.disk.get("checkpoint", first.checkpoint_key, 86400)
        data["samples"][0].append(data["samples"][0][0])
        self.assertTrue(first.disk.put("checkpoint", first.checkpoint_key, data))
        fresh = self.scan()
        fresh.resume(fields)
        self.assertFalse(fresh.seen)
        first.save_progress()
        changed = self.scan()
        changed.retries.add(first.samples[self.wait][0].scene + "other")
        changed.resume(fields)
        self.assertFalse(changed.seen)

    def test_resume_preserves_extended_window_boundary_and_exclusions(self):
        self.rows = self.rows[:4] + self.rows[-1:]
        self.rows.append(evidence(7, days=1))
        self.rows[-1][0]["status"] = "stopped"
        first = self.scan()
        real_slice = first._history_slice.side_effect
        def interrupted(low, high, include):
            if low < NOW - timedelta(days=40):
                raise suggestions.Stopped()
            return real_slice(low, high, include)
        first._history_slice.side_effect = interrupted
        with self.assertRaises(suggestions.Stopped):
            suggestions.collect_history(first, self.fields, Mock())
        resumed = self.scan(NOW + timedelta(minutes=3))
        windows = suggestions.collect_history(resumed, self.fields, Mock())
        self.assertEqual(windows[self.target], 90)
        self.assertEqual(len(resumed.samples[self.target]), 5)
        self.assertEqual(sum(resumed.excluded["test-plan"].values()), 1)
        self.assertEqual(resumed._history_slice.call_args_list[0].args[1], first.cursors[30, 90])

    def test_discard_checkpoint_when_stale_or_config_or_target_set_changes(self):
        scan = self.scan()
        suggestions.collect_history(scan, self.fields, Mock())
        for change in ("age", "fields", "retry", "plan"):
            with self.subTest(change=change):
                now = NOW + timedelta(days=2 if change == "age" else 0)
                if change == "plan":
                    self.plan["executeScope"] = "all"
                restored = self.scan(now)
                if change == "retry":
                    restored.retries = {scan.samples[self.target][0].job}
                restored.resume([self.wait] if change == "fields" else self.fields)
                self.assertFalse(restored.seen)
                self.assertFalse(restored.cursors)

    def test_invalid_ai_does_not_repeat_across_entire_batch_or_get_cached(self):
        ready = {t: Suggestion(20, [], 30, "", {}) for t in self.fields}
        disk = Mock()
        disk.get.return_value = None
        emit = Mock()
        with patch("rpa_monitor.config.load_settings", return_value={}), patch.object(
                suggestions, "analyze", return_value=(None, "AI 输出无效")) as ai:
            suggestions.analyze_formulas(self.plans, self.fields, ready, Event(), emit, disk=disk)
        ai.assert_called_once()
        disk.put.assert_not_called()
        self.assertIn("还需处理 2 项", emit.call_args.args[1])

    def test_ai_cache_is_bound_to_prompt_and_evidence_and_retries_incomplete_fields(self):
        ready = {t: Suggestion(20, [], 30, "", {}) for t in self.fields}
        emit = Mock()
        self.enterContext(patch("rpa_monitor.config.load_settings", return_value={"ai_backend": "cli"}))
        ai = self.enterContext(patch.object(suggestions, "analyze", side_effect=[
            (20, "合理"), suggestions.AIUnavailable("测试后端中断"), (None, "人工复核：周期特殊"),
            (21, "高峰期"), (22, "高峰期")]))
        def run():
            suggestions.analyze_formulas(self.plans, self.fields, ready, Event(), emit,
                                         disk=timeout_cache.EvidenceCache())
        run()
        run()
        run()
        self.assertEqual(ai.call_count, 3)
        self.assertIn("复用 2 项", emit.call_args.args[1])
        timeout_cache.save_prompt("关注峰值")
        run()
        self.assertEqual(ai.call_count, 5)
        ai.side_effect = [(23, "新样本")]
        ready[self.wait].value = 22
        run()
        self.assertEqual(ai.call_count, 6)


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.plan = fixture()
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        for module in (timeout_batch, storage):
            patcher = patch.object(module, "DATA_DIR", Path(self.folder.name))
            patcher.start()
            self.addCleanup(patcher.stop)
        layout = patch.object(storage, "ensure_layout")
        layout.start()
        self.addCleanup(layout.stop)
        self.timeline = {self.plan["scheduleUuid"]: deepcopy(self.plan)}
        self.session = Mock()
        self.session.read.side_effect = lambda uid: deepcopy(self.timeline[uid])
        self.session.submit_update.side_effect = self.update

    def update(self, proposed):
        # Verify that intent has reached disk before any simulated request.
        self.assertIn("结果待核实", [p["status"] for p in read_ledger()[-1]["plans"]])
        self.timeline[proposed["scheduleUuid"]] = deepcopy(proposed)

    def change(self, app="", value="无", plan=None):
        plan = plan or self.plan
        target = Target(plan["scheduleUuid"], app)
        current = read_value(plan, target)
        return Change(target, plan["name"], app or "等待", current,
                      desired_value(current, target, value), "手填")

    def test_single_update_multi_slot_disabled_and_preserves_other_changes(self):
        self.timeline["test-plan"]["cronInterface"]["hour"] = 9
        self.timeline["test-plan"]["waitTimeoutSettings"]["waitTimeout"] = 600
        batch, expired = execute_batch(self.session, [self.change(), self.change("test-app", "100")])
        self.assertFalse(expired)
        self.assertEqual(batch["plans"][0]["status"], "已确认")
        self.session.submit_update.assert_called_once()
        changed = self.timeline["test-plan"]
        self.assertFalse(changed["enabled"])
        self.assertEqual(changed["cronInterface"]["hour"], 9)
        self.assertFalse(changed["enabledWaitTimeout"])
        self.assertEqual(changed["waitTimeoutSettings"]["waitTimeout"], 600)
        self.assertEqual(changed["robots"][1], self.plan["robots"][1])

    def test_conflict_skips_whole_plan(self):
        self.timeline["test-plan"]["waitTimeoutSettings"]["waitTimeoutMin"] = 11
        batch, _ = execute_batch(self.session, [self.change(), self.change("test-app", "100")])
        self.session.submit_update.assert_not_called()
        self.assertEqual(batch["plans"][0]["status"], "冲突跳过")
        self.assertIn("11 分钟", batch["plans"][0]["skipped"][0])

    def test_ambiguous_timeout_only_reads_back_once(self):
        self.session.submit_update.side_effect = TimeoutError()
        batch, _ = execute_batch(self.session, [self.change()])
        self.session.submit_update.assert_called_once()
        self.assertEqual(self.session.read.call_count, 2)
        self.assertEqual(batch["plans"][0]["status"], "结果待核实")
        self.assertEqual(undo_changes(batch), [])

    def test_response_ack_does_not_replace_readback(self):
        self.session.submit_update.side_effect = None
        batch, _ = execute_batch(self.session, [self.change()])
        self.assertEqual(batch["plans"][0]["status"], "结果待核实")

    def test_expired_stops_remaining_changes(self):
        other = {**self.plan, "scheduleUuid": "other-plan"}
        self.timeline["other-plan"] = other
        self.session.submit_update.side_effect = LoginExpired()
        batch, expired = execute_batch(self.session, [self.change(), self.change(plan=other)])
        self.assertTrue(expired)
        self.session.read.assert_called_once_with("test-plan")
        self.assertEqual([p["status"] for p in batch["plans"]], ["结果待核实", "未执行"])

    def test_undo_skips_only_changed_field_and_remains_previewed(self):
        batch, _ = execute_batch(self.session, [self.change(), self.change("test-app", "100")])
        items = undo_changes(read_ledger()[0])
        self.timeline["test-plan"]["robots"][0]["runTimeoutSettings"]["runTimeoutMin"] = 11
        kept, skipped = check_undo(self.session, items, lambda: None)
        self.assertEqual([row.target.app_id for row in kept], [""])
        self.assertEqual(len(skipped), 1)
        undo, _ = execute_batch(self.session, items, undo=batch["id"])
        self.assertEqual(undo["plans"][0]["status"], "已确认")
        self.assertEqual(len(undo["plans"][0]["skipped"]), 1)
        final = self.timeline["test-plan"]
        self.assertTrue(final["enabledWaitTimeout"])
        self.assertEqual(final["robots"][0]["runTimeoutSettings"]["runTimeoutMin"], 11)

    def test_partial_undo_only_restores_wait_and_cannot_be_replayed(self):
        batch, _ = execute_batch(self.session, [self.change(), self.change("test-app", "100")])
        fields = undo_changes(read_ledger()[0])
        wait, run = fields
        result, _ = execute_batch(self.session, [wait], undo=batch["id"])
        self.assertEqual(result["plans"][0]["status"], "已确认")
        self.assertTrue(self.timeline["test-plan"]["enabledWaitTimeout"])
        self.assertEqual(read_value(self.timeline["test-plan"], run.target).minutes, 100)
        ledger = read_ledger()
        self.assertEqual(undo_changes(ledger[0], later=ledger[1:]), [run])
        self.assertEqual(undo_changes(ledger[1]), [])
        self.timeline["test-plan"]["enabledWaitTimeout"] = False
        again, _ = execute_batch(self.session, [wait], undo=batch["id"])
        self.assertEqual(again["plans"][0]["status"], "无可写变更")
        self.assertEqual(self.session.submit_update.call_count, 2)

    def test_undo_excludes_later_unverified_changes(self):
        batch, _ = execute_batch(self.session, [self.change(), self.change("test-app", "100")])
        self.session.submit_update.side_effect = TimeoutError()
        change = self.change("test-app", "110", plan=self.timeline["test-plan"])
        later, _ = execute_batch(self.session, [change])
        self.assertEqual(later["plans"][0]["status"], "结果待核实")
        self.assertEqual([c.target for c in undo_changes(batch, later=[later])], [Target("test-plan")])

    def test_repeated_application_slots_require_stable_identity(self):
        self.plan["robots"][1]["robotUuid"] = "test-app"
        self.assertEqual(list(slot_targets(self.plan)), [None, None])
        for index, row in enumerate(self.plan["robots"]):
            row["slotUuid"] = f"slot-{index}"
        first, second = list(slot_targets(self.plan))
        self.assertNotEqual(first, second)
        self.assertNotEqual(config_hash(self.plan), config_hash(fixture()))
