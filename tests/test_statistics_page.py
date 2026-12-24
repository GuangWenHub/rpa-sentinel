"""Statistics page data contract independent of the browser rendering engine."""
import unittest
from rpa_monitor.execution_history import collect_history
from rpa_monitor.statistics import calculate


class StatisticsPageTests(unittest.TestCase):
    def test_visuals_sort_gap_today_and_heat_intensity(self):
        rows = [{"jobUuid": "a", "taskName": "A", "triggerTime": "2026-11-01", "status": "error"},
                {"jobUuid": "b", "taskName": "B", "triggerTime": "2026-11-03", "status": "error"},
                {"jobUuid": "c", "taskName": "B", "triggerTime": "2026-11-03", "status": "error"},
                {"jobUuid": "d", "taskName": "B", "triggerTime": "2026-11-03", "status": "finish"}]
        payload = calculate(rows, {}, {}, "2026-11-01", "2026-11-30")
        self.assertEqual(payload["rankings"]["rate"][0]["name"], "A")
        self.assertEqual(payload["rankings"]["count"][0]["name"], "B")
        daily = payload["trends"]["day"]
        self.assertEqual([item["failure"] for item in daily[:3]], [1, 0, 2])
        self.assertEqual([item["successRate"] for item in daily[:3]], [0, None, 33.33])
        self.assertEqual(payload["trends"]["month"][0]["successRate"], 25)

    def test_recovered_failure_remains_in_final_details_and_all_views_agree(self):
        original = {"jobUuid": "a", "taskName": "6:00萝卜", "triggerTime": "2026-11-12", "status": "error"}
        facts = collect_history([original])
        rows = [{**original, "status": "finish"}]
        for mode, failure in (("attempts", 1), ("final", 0)):
            samples = []
            data = calculate(rows, {}, {"retry_mode": mode}, "2026-11-01", "2026-11-30",
                             failure_history=facts, samples=samples)
            for item in (data["summary"], data["daily"]["2026-11-12"], data["failureDetails"]["rate"][0],
                         data["trends"]["day"][11], data["trends"]["month"][0]):
                self.assertEqual((item["failure"], item["historicalFailure"], item["recovered"]), (failure, 1, 1))
            self.assertEqual(len(data["rankings"]["rate"]), failure)
            self.assertEqual(len(samples), 1)
            self.assertEqual(samples[0]["outcome"], "failure" if failure else "success")

    def test_week_picker_handles_cross_year_and_week_53(self):
        weeks = calculate([], {}, {}, "2020-12-28", "2021-01-03")["trends"]["week"]
        self.assertEqual(len(weeks), 1)
        self.assertEqual((weeks[0]["label"], weeks[0]["end"]), ("2020-W53", "2021-01-03"))
        self.assertIsNone(weeks[0]["successRate"])

    def test_selected_rpas_remain_distinct_for_all_time_granularities(self):
        names = ["每日_样例甲", "每日_样例乙", "其他任务"]
        rows = [{"jobUuid": str(i), "taskName": name, "triggerTime": "2026-11-12", "status": "finish"}
                for i, name in enumerate(names)]
        data = calculate(rows, {}, {}, "2026-11-01", "2026-11-30", rpa=names[:2])
        self.assertCountEqual(data["selectedRpas"], names[:2])
        for trend in data["trends"].values():
            self.assertEqual(sum(row["total"] for row in trend), 2)

    def test_six_week_month_keeps_last_day_and_emits_no_success_rate_without_samples(self):
        trends = calculate([], {}, {}, "2021-05-01", "2021-05-31")["trends"]
        self.assertEqual(len(trends["week"]), 6)
        self.assertEqual(len(trends["day"]), 31)
        self.assertEqual(trends["day"][-1]["label"], "2021-05-31")
        self.assertIsNone(trends["day"][-1]["successRate"])
