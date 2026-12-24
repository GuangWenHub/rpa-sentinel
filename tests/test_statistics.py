import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import patch

from rpa_monitor import statistics as stats, storage


def job(key, status, day="2026-11-01", name="每日任务"):
    return {"jobUuid": key, "status": status, "triggerTime": day + " 08:00:00", "taskName": name}


class StatisticsTests(unittest.TestCase):
    def test_trends_weight_samples_and_keep_empty_cross_year_periods(self):
        rows = [job("a", "finish", "2020-12-31")]
        rows += [job(str(i), "error", "2021-01-01") for i in range(3)]
        result = stats.calculate(rows, {}, {}, "2020-12-28", "2021-02-01")
        self.assertEqual(result["trends"]["week"][0]["label"], "2020-W53")
        self.assertEqual(result["trends"]["week"][0]["successRate"], 25)
        self.assertIsNone(result["trends"]["day"][0]["successRate"])
        self.assertEqual([x["successRate"] for x in result["trends"]["month"]], [100, 0, None])
        self.assertEqual(result["trends"]["month"][-1]["end"], "2021-02-01")

    def test_failure_rankings_support_both_metrics_with_same_rules(self):
        rows = [job("a", "error", name="A"), job("b", "error", name="B"), job("c", "error", name="B")]
        rows += [job(f"s{i}", "finish", name="B") for i in range(3)]
        rows += [job("loop", "error", name="10min_demo"), job("good", "finish", name="C")]
        result = stats.calculate(rows, {}, {"exclude_loops": True}, "2026-11-01", "2026-11-30")
        self.assertEqual([x["name"] for x in result["rankings"]["rate"]], ["A", "B"])
        self.assertEqual([x["name"] for x in result["rankings"]["count"]], ["B", "A"])
        self.assertEqual(result["rankings"]["rate"][1]["failureRate"], 40)

    def test_today_independent_of_historical_range_and_uses_beijing_date_and_selection(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(storage, "DATA_DIR", Path(folder)), patch.object(storage, "ensure_layout"), patch.object(stats, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 11, 12, 0, 30, tzinfo=timezone.utc)
            storage.write_json("run_records.json", [job("old", "error"), job("now", "finish", "2026-11-12"), job("other", "error", "2026-11-12", "B")])
            result = stats.report("2026-11-01", "2026-11-01", ["每日任务"])
            self.assertEqual(result["summary"]["successRate"], 0)
            self.assertEqual(result["today"]["date"], "2026-11-12")
            self.assertEqual(result["today"]["total"], 1)
            self.assertEqual(result["today"]["successRate"], 100)

    def test_multi_rpa_filter_aggregates_only_selected_execution_samples(self):
        rows = [job("a", "finish", name="A"), job("b", "error", name="B"), job("c", "error", name="C")]
        result = stats.calculate(rows, {}, {}, "2026-11-01", "2026-11-30", ["A", "B", "A"])
        self.assertEqual(result["summary"]["successRate"], 50)
        self.assertEqual(result["summary"]["total"], 2)
        self.assertEqual(result["daily"]["2026-11-01"]["failure"], 1)
        self.assertEqual([item["name"] for item in result["rpas"]], ["A", "B"])
        self.assertEqual(result["selectedRpas"], ["A", "B"])
    def test_advanced_exclusion_applies_to_summary_details_calendar_and_chain(self):
        rows = [job("ordinary", "finish"),
                {"jobUuid": "advanced", "robotName": "高级应用", "status": "error", "triggerTime": "2026-11-01 08:00:00"},
                {"jobUuid": "retry", "robotName": "高级应用", "status": "finish", "triggerTime": "2026-11-02 08:00:00"}]
        chains = {"advanced": {"history": [{"job_uuid": "advanced", "new_job_uuid": "retry"}]}}
        for mode in ("attempts", "final"):
            result = stats.calculate(rows, chains, {"exclude_advanced": True, "retry_mode": mode}, "2026-11-01", "2026-11-30")
            self.assertEqual(result["summary"]["total"], 1)
            self.assertEqual(result["summary"]["successRate"], 100.0)
            self.assertEqual([x["name"] for x in result["rpas"]], ["每日任务"])
            self.assertEqual(result["daily"]["2026-11-01"]["failure"], 0)
            self.assertNotIn("2026-11-02", result["daily"])
        self.assertFalse(stats.validate_rules({})["exclude_advanced"])
        with self.assertRaises(ValueError): stats.validate_rules({"exclude_advanced": "true"})

    def test_denominator_and_dedup(self):
        rows = [job("a", "finish"), job("a", "finish"), job("b", "error"), job("c", "running"), job("d", "cancel")]
        result = stats.calculate(rows, {}, {}, "2026-11-01", "2026-11-30")
        self.assertEqual(result["summary"], {"total": 4, "success": 1, "failure": 1, "other": 2, "denominator": 2, "successRate": 50.0, "historicalFailure": 1, "recovered": 0})

    def test_loop_and_stopped_options(self):
        rows = [job("a", "finish", name="10min_demo"), job("b", "cancel")]
        result = stats.calculate(rows, {}, {"exclude_loops": True, "stopped_as_failure": True}, "2026-11-01", "2026-11-30")
        self.assertEqual(result["summary"]["failure"], 1)
        self.assertEqual(result["excludedLoops"], 1)

    def test_report_applies_custom_loop_settings_to_history_today_and_cache(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(storage, "DATA_DIR", Path(folder)), patch.object(storage, "ensure_layout"), patch.object(stats, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 11, 1, 0, 30, tzinfo=timezone.utc)
            storage.write_json("run_records.json", [job("a", "finish"), job("b", "error", name="自定义循环")])
            stats.save_rules({"exclude_loops": True})
            with patch.object(stats, "load_settings", return_value={"loop_task_names": ["自定义循环"]}):
                result = stats.report("2026-11-01", "2026-11-01")
            self.assertEqual((result["excludedLoops"], result["summary"]["total"], result["today"]["total"]), (1, 1, 1))
            with patch.object(stats, "load_settings", return_value={"loop_task_names": []}):
                result = stats.report("2026-11-01", "2026-11-01")
            self.assertEqual((result["excludedLoops"], result["summary"]["total"], result["today"]["total"]), (0, 2, 2))
            self.assertEqual(len(storage.read_json("statistics_cache.json", {})), 2)

    def test_retry_cross_date_and_unrelated_success(self):
        rows = [job("a", "error"), job("b", "finish", "2026-11-02"), job("c", "error")]
        chains = {"a": {"history": [{"job_uuid": "a", "new_job_uuid": "b"}]}}
        result = stats.calculate(rows, chains, {"retry_mode": "final"}, "2026-11-01", "2026-11-01")
        self.assertEqual(result["summary"]["successRate"], 50.0)
        self.assertEqual(result["daily"]["2026-11-01"]["failure"], 1)
        independent = stats.calculate(rows, chains, {}, "2026-11-01", "2026-11-01")
        self.assertEqual(independent["summary"]["successRate"], 0)

    def test_missing_retry_is_not_success(self):
        chains = {"a": {"history": [{"job_uuid": "a", "new_job_uuid": "missing"}]}}
        result = stats.calculate([job("a", "error")], chains, {"retry_mode": "final"}, "2026-11-01", "2026-11-30")
        self.assertIsNone(result["summary"]["successRate"])
        self.assertEqual(result["summary"]["other"], 1)

    def test_timezone_and_rpa_filter(self):
        rows = [job("a", "finish", name="应用A"), {**job("b", "error", name="应用B"), "triggerTime": "2026-10-31T17:00:00Z"}]
        result = stats.calculate(rows, {}, {}, "2026-11-01", "2026-11-01", "应用B")
        self.assertEqual(result["summary"]["failure"], 1)
        self.assertIsNone(stats.calculate([], {}, {}, "2026-11-01", "2026-11-02")["summary"]["successRate"])

    def test_cache_clear_protects_evidence_and_rejects_stale_preview(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(storage, "DATA_DIR", Path(folder)), patch.object(storage, "ensure_layout"):
            storage.write_json("run_records.json", [job("a", "error")])
            storage.write_json("statistics_cache.json", {"one": {"result": 1}})
            preview = stats.clear_cache()
            storage.write_json("statistics_cache.json", {"changed": {}})
            with self.assertRaises(ValueError): stats.clear_cache(preview["version"])
            preview = stats.clear_cache()
            self.assertEqual(stats.clear_cache(preview["version"])["cleared"], 1)
            self.assertEqual(storage.read_json("run_records.json", [])[0]["jobUuid"], "a")


    def test_web_drilldown_matches_counts_and_never_returns_raw_input(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(storage,"DATA_DIR",Path(folder)), patch.object(storage,"ensure_layout"):
            rows = [dict(job(str(i),"error"), password="redacted-test", robotClientName="bot-02") for i in range(57)]
            rows.append(job("b","finish",name="B"))
            storage.write_json("run_records.json", rows)
            r = stats.report("2026-11-01", "2026-11-01", with_samples=True)
            body = {"detailId":r["detailId"],"start":r["start"],"end":r["end"],"outcome":"failure"}
            results = stats.details(body)
            self.assertEqual(results["total"], r["summary"]["failure"])
            self.assertEqual(len(results["rows"]),50)
            self.assertEqual(len(stats.details({**body, "offset":50})["rows"]),7)
            self.assertNotIn("redacted-test", str(results))
            self.assertEqual(stats.details({**body,"name":"B"})["total"], 0)
            stats.clear_cache(stats.clear_cache()["version"])
            with self.assertRaises(ValueError):
                stats.details(body)


if __name__ == "__main__": unittest.main()
