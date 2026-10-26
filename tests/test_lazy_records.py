import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication
from app.qt_console import MainWindow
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


class LazyWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.commands = []
        for patcher in [patch.object(MainWindow, "run_cli", autospec=True, side_effect=lambda w,args,success,label,on_error=None:self.commands.append((args,success,on_error))), patch.object(MainWindow, "_build_tray")]:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.window = MainWindow()
        self.window.scheduler.stop()
        self.window.records_loaded({"rows": [record("one"),record("two")], "nextBefore": "2026-10-03T14:00:00+08:00", "hasMore": True})
        self.commands.clear()
        self.addCleanup(self.dispose)

    def dispose(self):
        self.window.exit_requested = True
        self.window.details_timer.stop()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_initial_refresh_requests_recent_week_only(self):
        self.window.history_before = ""
        self.window.refresh_records()
        self.assertEqual(self.commands[0][0], ["data", "--view", "attention", "--recent-days", "7"])

    def test_scrolling_appends_without_rebuilding_existing_buttons(self):
        window = self.window
        window.select_job("one")
        controls = window.table.cellWidget(0,7)
        window.maybe_load_history(window.table.verticalScrollBar().maximum())
        self.assertEqual(self.commands[0][0][-2:], ["--before", "2026-10-03T14:00:00+08:00"])
        self.commands[0][1]({"rows": [record("old",8),record("one")], "nextBefore":"2026-09-26T14:00:00+08:00", "hasMore":False})
        self.assertEqual(window.table.rowCount(),3)
        self.assertIs(window.table.cellWidget(0,7),controls)
        self.assertEqual(window.selected_row()["job_uuid"],"one")
        self.assertEqual(window.visible_row_by_id["old"],2)

    def test_stale_history_during_handling_does_not_advance_cursor(self):
        window = self.window
        window.maybe_load_history(window.table.verticalScrollBar().maximum())
        callback = self.commands[0][1]
        before = window.history_before
        window.set_handling_status("one","resolved")
        callback({"rows":[record("old",8)],"nextBefore":"older","hasMore":False})
        self.assertEqual(window.history_before,before)
        self.assertNotIn("old",window.row_by_id)
        self.assertFalse(window.history_loading)

    def test_scroll_wheel_loads_history_when_initial_rows_do_not_fill_screen(self):
        event = QWheelEvent(QPointF(5,5), QPointF(5,5), QPoint(), QPoint(0,-120), Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
        self.app.sendEvent(self.window.table.viewport(), event)
        self.app.processEvents()
        self.assertEqual(self.commands[0][0][-2:], ["--before", "2026-10-03T14:00:00+08:00"])

    def test_view_round_trip_discards_old_history_response(self):
        window = self.window
        window.maybe_load_history(0)
        callback = self.commands[0][1]
        window.change_view("all")
        window.change_view("attention")
        callback({"rows":[record("old",8)],"nextBefore":"older","hasMore":False})
        self.assertNotIn("old",window.row_by_id)
        self.assertEqual(window.history_before,"")
        self.app.processEvents()
        self.assertEqual(self.commands[-1][0], ["data","--view","attention","--recent-days","7"])

    def test_history_failure_can_be_retried(self):
        self.window.maybe_load_history(0)
        self.commands[0][2]("test failure")
        self.assertFalse(self.window.history_loading)
        self.window.maybe_load_history(0)
        self.assertEqual(len(self.commands),2)

    def test_view_change_refreshes_after_history_failure(self):
        self.window.maybe_load_history(0)
        failure = self.commands[0][2]
        self.window.change_view("all")
        failure("test failure")
        self.app.processEvents()
        self.assertEqual(self.commands[-1][0], ["data", "--view", "all", "--recent-days", "7"])

    def test_click_defers_screenshot_and_directly_selects_target_row(self):
        with patch.object(self.window,"set_screenshot") as screenshot:
            self.window.set_handling_status("two","resolved")
            screenshot.assert_not_called()
            self.assertEqual(self.window.selected_row()["job_uuid"],"two")
            self.assertTrue(self.window.details_timer.isActive())

    def test_week_page_card_counts_only_loaded_records(self):
        self.assertEqual(self.window.total_value.text(),"2")
        self.assertEqual(self.window.attention_value.text(),"2")

    def test_filter_rebuild_keeps_id_index_accurate(self):
        self.window.search.setText("two")
        self.assertEqual(self.window.visible_row_by_id,{"two":0})
        self.window.set_handling_status("two","resolved")
        self.commands[0][1]({"ok":True})
        self.assertEqual(self.window.table.item(0,7).text(),"已解决")


if __name__ == "__main__":
    unittest.main()
