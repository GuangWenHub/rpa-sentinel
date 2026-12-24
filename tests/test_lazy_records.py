import unittest
from datetime import datetime, timedelta, timezone
from rpa_monitor.record_pages import weekly_page

NOW = datetime(2026, 10, 10, 14, tzinfo=timezone(timedelta(hours=8)))


def record(uid, days=0):
    return {"job": {"jobUuid": uid, "taskName": uid, "triggerTime": (NOW - timedelta(days=days)).isoformat(), "statusCn": "异常"}, "handlingStatus": "pending", "needsAttention": True}


class WeeklyPageTests(unittest.TestCase):
    def test_first_week_and_next_week_do_not_duplicate_boundary_record(self):
        rows = [record("today"), record("boundary", 7), record("old", 8), record("older", 16)]
        first = weekly_page(rows, now=NOW)
        self.assertEqual([r["job"]["jobUuid"] for r in first["rows"]], ["today", "boundary"])
        self.assertTrue(first["hasMore"])
        second = weekly_page(rows, before=first["nextBefore"], now=NOW)
        self.assertEqual([r["job"]["jobUuid"] for r in second["rows"]], ["old"])
        self.assertTrue(second["hasMore"])
        third = weekly_page(rows, before=second["nextBefore"], now=NOW)
        self.assertEqual([r["job"]["jobUuid"] for r in third["rows"]], ["older"])
        self.assertFalse(third["hasMore"])

    def test_refresh_preserves_expanded_history_and_adds_new_record(self):
        rows = [record("new"), record("old", 12), record("older", 20)]
        result = weekly_page(rows, since=(NOW - timedelta(days=14)).isoformat(), now=NOW)
        self.assertEqual(len(result["rows"]), 2)
        self.assertTrue(result["hasMore"])

    def test_undated_records_remain_visible_only_on_first_page(self):
        row = {"job": {"jobUuid": "undated"}}
        self.assertEqual(len(weekly_page([row], now=NOW)["rows"]), 1)
        self.assertEqual(weekly_page([row], before=NOW.isoformat(), now=NOW)["rows"], [])

    def test_timezone_and_invalid_range(self):
        row = record("utc")
        row["job"]["triggerTime"] = "2026-10-03T06:00:00Z"
        self.assertEqual(len(weekly_page([row], now=NOW)["rows"]), 1)
        with self.assertRaises(ValueError):
            weekly_page([], days=0, now=NOW)
