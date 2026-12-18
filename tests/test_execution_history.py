import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rpa_monitor import storage, statistics, monitor
from rpa_monitor.execution_history import collect_history, persist_history, read_history


def job(uid="original", status="error", name="任务", day="2026-11-12", schedule=None):
    result = {"jobUuid": uid, "status": status, "taskName": name, "robotUuid": "app", "triggerTime": day + " 06:00:00"}
    if schedule: result["scheduleUuid"] = schedule
    return result


class ExecutionHistoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(); self.addCleanup(directory.cleanup)
        for patcher in (patch.object(storage, "DATA_DIR", Path(directory.name)), patch.object(storage, "ensure_layout")):
            patcher.start(); self.addCleanup(patcher.stop)

    def test_same_id_failure_then_success_is_failure_and_recovery_not_two_attempts(self):
        original = job(); current = job(status="finish")
        facts = collect_history([original] * 5)
        for _ in range(3): facts = collect_history([current], existing=facts)
        result = statistics.calculate([current], {}, {}, "2026-11-01", "2026-11-30", failure_history=facts)
        self.assertEqual((result["summary"]["total"], result["summary"]["failure"], result["summary"]["recovered"]), (1, 1, 1))
        self.assertEqual(result["summary"]["successRate"], 0)
        self.assertEqual(result["rankings"]["rate"][0]["failure"], 1)
        self.assertEqual(result["daily"]["2026-11-12"]["failure"], 1)
        self.assertEqual(sum(x["failure"] for x in result["trends"]["week"]), 1)
        final = statistics.calculate([current], {}, {"retry_mode": "final"}, "2026-11-01", "2026-11-30", failure_history=facts)
        self.assertEqual(final["summary"]["successRate"], 100)
        self.assertEqual(final["summary"]["historicalFailure"], 1)
        self.assertEqual(final["summary"]["recovered"], 1)
        self.assertEqual(final["failureDetails"]["rate"][0]["historicalFailure"], 1)

    def test_manual_resolved_without_failure_or_success_is_not_evidence(self):
        facts = collect_history([], [{"job": job(status="running"), "resolved": True}])
        self.assertFalse(facts)
        facts = collect_history([], [{"job": job(), "resolved": True}])
        result = statistics.calculate([job(status="running")], {}, {}, "2026-11-12", "2026-11-12", failure_history=facts)
        self.assertEqual(result["summary"]["failure"], 1)
        self.assertEqual(result["summary"]["recovered"], 0)
        final = statistics.calculate([job(status="running")], {}, {"retry_mode": "final"}, "2026-11-12", "2026-11-12", failure_history=facts)
        self.assertEqual(final["summary"]["denominator"], 0)

    def test_cross_id_retry_preserves_root_and_only_final_merges(self):
        rows = [job(), job("child", "finish", day="2026-11-14")]
        chains = {"original": {"history": [{"job_uuid": "original", "new_job_uuid": "child"}]}}
        original = statistics.calculate(rows, chains, {}, "2026-11-12", "2026-11-14")
        self.assertEqual((original["summary"]["total"], original["summary"]["failure"], original["summary"]["success"], original["summary"]["recovered"]), (2, 1, 1, 1))
        final = statistics.calculate(rows, chains, {"retry_mode": "final"}, "2026-11-12", "2026-11-12")
        self.assertEqual(final["summary"]["total"], 1)
        self.assertEqual(final["summary"]["successRate"], 100)
        self.assertEqual(final["summary"]["historicalFailure"], 1)

    def test_plan_identity_separates_same_names_and_merges_verified_rename(self):
        rows = [job("a", name="旧名", schedule="plan1"), job("b", "finish", "新名", "2026-11-14", "plan1"), job("c", name="新名", schedule="plan2")]
        result = statistics.calculate(rows, {}, {}, "2026-11-01", "2026-11-30")
        self.assertEqual(len(result["rpas"]), 2)
        p1 = next(x for x in result["rpas"] if x["scheduleUuid"] == "plan1")
        self.assertEqual(p1["total"], 2); self.assertEqual(p1["aliases"], ["新名", "旧名"])
        selected = statistics.calculate(rows, {}, {}, "2026-11-01", "2026-11-30", [p1["name"]])
        self.assertEqual(selected["summary"]["total"], 2)
        unnamed = statistics.calculate([job("a", name="6:00计划"), job("b", name="6:30计划")], {}, {}, "2026-11-01", "2026-11-30")
        self.assertEqual(len(unnamed["rpas"]), 2)

    def test_same_id_verified_plan_rename_keeps_alias_and_original_failure_date(self):
        facts = collect_history([job(name="旧名", schedule="plan1")])
        row = job(status="finish", name="新名", day="2026-11-14", schedule="plan1")
        result = statistics.calculate([row], {}, {}, "2026-11-12", "2026-11-12", failure_history=facts)
        self.assertEqual(result["rpas"][0]["name"], "新名")
        self.assertEqual(result["rpas"][0]["aliases"], ["新名", "旧名"])
        self.assertEqual(result["summary"]["failure"], 1)
        self.assertIn("2026-11-12", result["daily"])

    def test_failure_survives_overwrite_recycle_purge_and_cache_cleanup(self):
        original = job(); original["remark"] = "private error"; original["screenshotUrl"] = "private signed URL"
        storage.write_json("run_records.json", [original])
        storage.write_json("run_records.json", [job(status="finish")])
        storage.write_ndjson("recycle_bin.ndjson", [{"job": original}])
        storage.write_ndjson("recycle_bin.ndjson", [])
        snapshot = read_history()
        preview = statistics.clear_cache(); statistics.clear_cache(preview["version"])
        result = statistics.report("2026-11-12", "2026-11-12")
        self.assertEqual(result["summary"]["failure"], 1)
        self.assertEqual(read_history(), snapshot)
        text = (storage.DATA_DIR / "execution_history.json").read_text(encoding="utf-8")
        self.assertNotIn("private", text); self.assertNotIn("screenshot", text)
        self.assertEqual(storage.read_json("run_records.json", [])[0]["status"], "finish")

    def test_backfill_uses_original_anomaly_and_preserves_operational_files_and_legacy_cache(self):
        storage.write_json("run_records.json", [job(status="finish")])
        storage.append_ndjson("anomalies.ndjson", {"job": job(), "handlingStatus": "ignored", "resolved": False})
        legacy = {"legacy-key": {"generatedAt": "old", "result": {"rpas": []}}}
        storage.write_json("statistics_cache.json", legacy)
        before = {name: (storage.DATA_DIR / name).read_bytes() for name in ("run_records.json", "anomalies.ndjson")}
        result = statistics.report("2026-11-12", "2026-11-12")
        self.assertEqual(result["summary"]["failure"], 1)
        self.assertEqual(result["summary"]["recovered"], 1)
        self.assertEqual(storage.read_json("statistics_cache.json", {})["legacy-key"], legacy["legacy-key"])
        for name, content in before.items(): self.assertEqual((storage.DATA_DIR / name).read_bytes(), content)

    def test_inline_merge_preserves_error_observed_before_success_detail(self):
        original = job(); before = copy.deepcopy(original)
        merged = monitor._merge([copy.deepcopy(original)], [job(status="finish")])[0]
        detail = monitor._merge_detail(original, job(status="finish"))
        self.assertEqual(original, before)
        for row in (merged, detail):
            self.assertEqual(row["status"], "finish")
            self.assertEqual(row["firstFailure"]["job"]["status"], "error")
            storage.write_json("run_records.json", [row])
            self.assertIn("original", read_history())

    def test_branched_final_chain_is_unknown_and_history_remains(self):
        rows = [job(), job("b", "finish"), job("c", "finish")]
        chain = {"original": {"history": [{"job_uuid": "original", "new_job_uuid": uid} for uid in ("b", "c")]}}
        result = statistics.calculate(rows, chain, {"retry_mode": "final"}, "2026-11-12", "2026-11-12")
        self.assertEqual(result["summary"]["denominator"], 0)
        self.assertEqual(result["summary"]["historicalFailure"], 1)

    def test_corrupt_ledger_is_not_silently_replaced(self):
        path = storage.DATA_DIR / "execution_history.json"; path.write_text("{bad", encoding="utf-8")
        with self.assertRaises(json.JSONDecodeError): persist_history([job()])
        self.assertEqual(path.read_text(encoding="utf-8"), "{bad")


if __name__ == "__main__": unittest.main()
