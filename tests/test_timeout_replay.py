from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from rpa_monitor import storage, timeout_cache, timeout_replay as replay


class ReplayTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        for owner, name, value in (
            (storage, "DATA_DIR", self.path), (replay, "DATA_DIR", self.path),
            (timeout_cache, "scope", lambda: "local"), (replay, "scope", lambda: "local"),
            (replay, "_local_retry_ids", lambda: set()),
        ):
            change = patch.object(owner, name, value)
            change.start()
            self.addCleanup(change.stop)
        fields = [{"name": name, "current": {"enabled": False}, "target": {"plan_id": "p", "app_id": app}}
                  for name, app in (("等待", ""), ("应用", "a"))]
        self.plan = {"enabled": True, "basis": "current", "name": "日常任务",
                     "fields": fields, "executeScope": "any"}
        self.observation = {"critical": "current", "basisVersion": 2, "since": "2026-01-01 00:00:00"}
        self.save_review()
        self.db = sqlite3.connect(self.path / replay.DATABASE)
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE evidence(scope,kind,key,saved,payload, PRIMARY KEY(scope,kind,key))")
        self.jobs, self.tasks, self.executions = {}, [], {}
        for index in range(9):
            start = datetime(2026, 1, index + 1, 9)
            scene, job = f"scene{index}", f"job{index}"
            task = {"taskUuid": scene, "sourceUuid": "p", "createTime": str(start), "sourceType": "period",
                    "status": "finish", "executeScope": "any", "remark": ""}
            self.tasks.append(task)
            run = {"sceneInstUuid": scene, "robotUuid": "a", "jobUuid": job, "status": "finish", "remark": ""}
            self.executions[scene] = [run]
            delay = 20 if index == 8 else 1
            began = start + timedelta(minutes=delay)
            duration = 17 if index == 7 else 10
            self.jobs[job] = {**run, "startTime": str(began), "endTime": str(began + timedelta(minutes=duration))}

    def save_review(self):
        timeout_cache.save_review({"p": self.plan})
        (self.path / replay.OBSERVATIONS).write_text(json.dumps({"p": self.observation}), encoding="utf-8")

    def cache(self, version="console-history-v2", account="local", low=1, high=10, kind="window"):
        def put(category, key, payload):
            self.db.execute("INSERT OR REPLACE INTO evidence VALUES (?,?,?,1,?)",
                            (account, category, json.dumps(key), json.dumps(payload)))
        start = str(datetime(2026, 1, low))
        end = str(datetime(2026, 1, high))
        put(kind, [version, start, end, True], [self.jobs, self.tasks, self.executions])
        for task in self.tasks:
            scene = task["taskUuid"]
            rows = self.executions[scene]
            key = [version, scene, task.get("updateTime"), task["status"], sorted(r["jobUuid"] for r in rows)]
            put("detail", key, {"sceneInstUuid": scene, "remark": "", "jobs": rows})
        self.db.commit()

    def test_calendar_holdout_deduplicates_overlaps_and_leaves_source_untouched(self):
        self.cache("console-history-v1")
        self.cache(low=2)
        self.cache(account="other", high=20)
        self.cache(high=18, kind="partial")
        before = {f.name: f.read_bytes() for f in self.path.iterdir()}
        report = replay.build_replay_report()
        self.assertIn("2026-01-01 至 2026-01-09", report)
        self.assertIn("2026-01-07 起检验", report)
        self.assertEqual(report.count("前期 6 次，检验 3 次，超限 1 次"), 2)
        self.assertIn("15 分钟，超限 1/3 次，最长 17 分", report)
        self.assertIn("15 分钟，超限 1/3 次，最长 20 分", report)
        self.assertEqual(before, {f.name: f.read_bytes() for f in self.path.iterdir()})

    def test_application_summary_deduplicates_and_respects_gaps_and_accounts(self):
        for start, end, ids, account in [(1, 3, ["old"], "local"), (4, 6, ["a", "b"], "local"),
                                         (6, 7, ["b", "c"], "local"), (7, 8, ["d"], "other")]:
            key = json.dumps(["jobs-v1", str(datetime(2026, 1, start)), str(datetime(2026, 1, end))])
            self.db.execute("INSERT INTO evidence VALUES (?, 'job_list', ?, 1, ?)",
                            (account, key, json.dumps(dict.fromkeys(ids, {}))))
        self.db.commit()
        self.assertIn("2026-01-04 00:00 至 2026-01-07 00:00 · 去重后 3 条", replay.application_cache_summary())
        self.assertIn("缺少连续", replay.build_replay_report())

    def test_historical_ai_is_separate_read_only_and_isolated(self):
        path = self.path / replay.REPLAY_REVIEW
        row = {"plan": "测试计划", "field": "应用", "samples": 9, "formula": 15,
               "ai": 16, "reason": "涵盖峰值"}
        data = {"version": 1, "scope": "local", "start": "2026-01-01 00:00:00",
                "end": "2026-01-10 00:00:00", "results": [
                    row, {**row, "ai": 12, "reason": "错误值"},
                    {**row, "ai": None, "reason": "人工复核：高峰期样本少"}]}
        path.write_text(json.dumps(data), encoding="utf-8")
        before = {f.name: f.read_bytes() for f in self.path.iterdir()}
        report = replay.saved_replay_review()
        self.assertIn("2026-01-01 至 2026-01-09 · 共 2 项", report)
        self.assertIn("AI 建议 16 分钟", report)
        self.assertIn("人工复核：高峰期样本少", report)
        self.assertNotIn("错误值", report)
        self.assertEqual(before, {f.name: f.read_bytes() for f in self.path.iterdir()})
        with patch.object(replay, "scope", return_value="other"):
            self.assertFalse(replay.saved_replay_review())

    def test_missing_scope_and_changes_cannot_generate_wait_or_stale_results(self):
        self.plan.pop("executeScope")
        self.save_review()
        self.cache("console-history-v1")
        report = replay.build_replay_report()
        self.assertIn("首启等待  ·  无可回测字段", report)
        self.assertIn("前期 6 次", report)
        self.observation["critical"] = "changed"
        self.save_review()
        self.assertNotIn("前期 6 次", replay.build_replay_report())

    def test_excludes_changed_overlap_retries_and_attempts_that_cross_the_cut(self):
        self.jobs["job5"]["endTime"] = "2026-01-07 00:10:00"
        self.cache()
        self.tasks[7]["sourceType"] = "manual"
        self.cache(low=3)
        with patch.object(replay, "_local_retry_ids", return_value={"job8"}):
            report = replay.build_replay_report()
        self.assertEqual(report.count("前期 5 次，检验 1 次，超限 0 次"), 2)

    def test_censored_execution_manual_task_and_scope_mismatch_are_not_successes(self):
        self.tasks[6]["sourceType"] = "manual"
        self.jobs["job7"]["status"] = "run_timeout"
        self.tasks[8].pop("executeScope")
        self.cache()
        report = replay.build_replay_report()
        self.assertIn("前期 6 次，检验 1 次，超限 0 次", report)
        self.assertIn("首启等待  ·  无可回测字段", report)

    def test_gap_and_unrelated_account_cannot_fill_in_missing_history(self):
        self.cache(account="other")
        self.cache(low=1, high=2)
        self.cache(low=3, high=4)
        self.assertIn("缺少连续两个完整自然日", replay.build_replay_report())

    def test_detail_key_must_match_application_list_and_task_version(self):
        self.cache()
        self.db.execute("UPDATE evidence SET scope='other' WHERE kind='detail' AND key LIKE '%scene7%'")
        self.db.commit()
        report = replay.build_replay_report()
        self.assertIn("前期 6 次，检验 2 次，超限 0 次", report)
        self.assertNotIn("最长 17 分", report)

    def test_same_execution_claimed_by_two_tasks_disqualifies_both(self):
        self.executions["scene7"][0]["jobUuid"] = "job6"
        self.cache()
        report = replay.build_replay_report()
        self.assertIn("前期 6 次，检验 1 次，超限 0 次", report)
        self.assertNotIn("最长 17 分", report)

    def test_updated_review_with_an_older_observation_does_not_reuse_history(self):
        self.plan["updateTime"] = "2026-01-07 06:00:00"
        self.observation["updated"] = "2026-01-04 06:00:00"
        self.save_review()
        self.cache()
        self.assertIn("应用执行  ·  无可回测字段", replay.build_replay_report())
