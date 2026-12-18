import unittest
from unittest.mock import patch
from datetime import date
from PySide6.QtCore import QDate, Qt, QEvent, QPoint
from PySide6.QtGui import QHelpEvent
from PySide6.QtWidgets import QApplication
from app.statistics_page import StatisticsPage, StatisticsRulesPage
from PySide6.QtCharts import QLineSeries, QScatterSeries
from rpa_monitor.statistics import calculate


class Host:
    def __init__(self): self.commands = []
    def run_cli(self, arguments, success, label, on_error=None):
        self.commands.append((arguments, success))


class StatisticsPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.app = QApplication.instance() or QApplication([])

    def test_visuals_sort_gap_today_and_heat_intensity(self):
        page = StatisticsPage(Host())
        rows = [{"jobUuid": "a", "taskName": "A", "triggerTime": "2026-11-01", "status": "error"},
                {"jobUuid": "b", "taskName": "B", "triggerTime": "2026-11-03", "status": "error"},
                {"jobUuid": "c", "taskName": "B", "triggerTime": "2026-11-03", "status": "error"},
                {"jobUuid": "d", "taskName": "B", "triggerTime": "2026-11-03", "status": "finish"}]
        payload = calculate(rows, {}, {}, "2026-11-01", "2026-11-30")
        payload["today"] = {"date": "2026-11-12", "total": 7, "successRate": 80}
        page.loaded(payload)
        self.assertEqual(page.today_total.text(), "7")
        self.assertEqual(page.today_rate.text(), "80.00%")
        self.assertEqual(page.table.item(0, 0).text(), "A")
        page.rank_mode.setCurrentIndex(1)
        self.assertEqual(page.table.item(0, 0).text(), "B")
        lines = [s for s in page.trend_chart.chart().series() if isinstance(s, QLineSeries)]
        self.assertEqual(len(lines), 2)  # no line connects across Nov 2 without samples
        points = next(s for s in page.trend_chart.chart().series() if isinstance(s, QScatterSeries))
        self.assertEqual(points.count(), 2)
        page.trend_mode.setCurrentIndex(2)
        points = next(s for s in page.trend_chart.chart().series() if isinstance(s, QScatterSeries))
        self.assertEqual(points.count(), 1)
        page.calendar_loaded(payload)
        light = page.calendar.item(0, 6).background().color()
        dark = page.calendar.item(1, 1).background().color()
        self.assertGreater(light.red(), dark.red())
        empty = page.calendar.item(1, 0)
        self.assertIn("—", empty.text())
        self.assertNotEqual(empty.background().color(), dark)
        page.close()

    def test_heatmap_color_is_rendered_under_table_stylesheet(self):
        from app.qt_console import APP_STYLE
        page = StatisticsPage(Host()); page.setStyleSheet(APP_STYLE); page.resize(1100, 900)
        page.calendar_loaded(calculate([{"jobUuid": "a", "taskName": "A", "triggerTime": "2026-11-01", "status": "error"}], {}, {}, "2026-11-01", "2026-11-30"))
        page.show(); self.app.processEvents()
        cell = page.calendar.item(0, 6); rectangle = page.calendar.visualItemRect(cell)
        image = page.calendar.viewport().grab().toImage()
        self.assertEqual(image.pixelColor(rectangle.x() + 5, rectangle.y() + 5), cell.background().color())
        page.close()

    def test_recovered_failure_remains_in_final_details_and_all_views_agree(self):
        page = StatisticsPage(Host())
        original = {"jobUuid": "a", "taskName": "6:00萝卜", "triggerTime": "2026-11-12", "status": "error"}
        from rpa_monitor.execution_history import collect_history
        facts = collect_history([original]); rows = [{**original, "status": "finish"}]
        payload = calculate(rows, {}, {}, "2026-11-01", "2026-11-30", failure_history=facts)
        page.loaded(payload); page.calendar_loaded(payload)
        self.assertEqual(page.table.item(0, 3).text(), "1")
        self.assertEqual(page.table.item(0, 7).text(), "1")
        self.assertEqual(page.table.item(0, 8).text(), "1")
        self.assertIn("失败 1", page.calendar.item(2, 3).text())
        final = calculate(rows, {}, {"retry_mode": "final"}, "2026-11-01", "2026-11-30", failure_history=facts)
        page.loaded(final); page.calendar_loaded(final)
        self.assertEqual(page.table.item(0, 3).text(), "0")
        self.assertEqual(page.table.item(0, 7).text(), "1")
        self.assertIn("曾失败执行 1", page.summary.text())
        self.assertIn("最终结果口径", page.info.text())
        self.assertIn("失败 0", page.calendar.item(2, 3).text())
        self.assertFalse(page.rank_chart.chart().series())
        page.close()

    def test_chart_labels_layout_and_delayed_tooltip_do_not_replace_data(self):
        page = StatisticsPage(Host())
        payload = calculate([{"jobUuid": "a", "taskName": "A", "triggerTime": "2026-11-01", "status": "error"}], {}, {}, "2026-11-01", "2026-11-30")
        page.loaded(payload)
        points = next(s for s in page.trend_chart.chart().series() if isinstance(s, QScatterSeries))
        self.assertTrue(points.pointLabelsVisible())
        self.assertEqual(points.pointLabelsFormat(), "@yPoint%")
        self.assertFalse(points.pointLabelsClipping())
        bars = page.rank_chart.chart().series()[0]
        self.assertTrue(bars.isLabelsVisible())
        self.assertEqual(bars.labelsFormat(), "@value%")
        page.rank_mode.setCurrentIndex(1)
        self.assertEqual(page.rank_chart.chart().series()[0].labelsFormat(), "@value")
        content_layout = page.table.parentWidget().layout()
        self.assertLess(content_layout.indexOf(page.rank_chart), content_layout.indexOf(page.table))
        self.assertLess(content_layout.indexOf(page.table), content_layout.indexOf(page.trend_scroll))
        self.assertGreater(page.trend_chart.minimumWidth(), 30 * 60)
        # Simulate the delayed generic tooltip event arriving after data hover.
        page.trend_chart.setToolTip("generic help must not override data")
        with patch("app.statistics_page.QToolTip.showText") as show:
            points.hovered.emit(points.at(0), True)
            self.assertIn("2026-11-01", show.call_args.args[1])
            self.assertIn("成功率", show.call_args.args[1])
            event = QHelpEvent(QEvent.ToolTip, QPoint(10, 10), QPoint(10, 10))
            self.assertTrue(self.app.sendEvent(page.trend_chart.viewport(), event))
            show.assert_called_once()
        page.close()

    def test_month_week_bounds_and_calendar_no_samples(self):
        host = Host(); page = StatisticsPage(host)
        page.month_picker.setDate(QDate(2026, 11, 12))
        self.assertEqual(page.bounds(), (date(2026, 11, 1), date(2026, 11, 30)))
        page.mode.setCurrentIndex(1)
        page.week_picker.setDate(QDate(2026, 11, 12))
        self.assertEqual(page.bounds(), (date(2026, 11, 9), date(2026, 11, 15)))
        page.calendar_loaded(calculate([], {}, {}, "2026-11-01", "2026-11-30"))
        self.assertIn("—", page.calendar.item(0, 6).text())
        page.close()

    def test_week_picker_handles_cross_year_and_week_53(self):
        page = StatisticsPage(Host()); page.mode.setCurrentIndex(1)
        page.week_picker.setDate(QDate(2021, 1, 1))
        self.assertEqual(page.week_picker.year.value(), 2020)
        self.assertEqual(page.week_picker.week.currentData(), 53)
        self.assertEqual(page.bounds(), (date(2020, 12, 28), date(2021, 1, 3)))
        self.assertIn("2021-01-03", page.week_picker.week.currentText())
        page.close()

    def test_search_resolves_typed_name_not_previous_selection(self):
        page = StatisticsPage(Host())
        page.rpa.set_names(["每日_生意参谋", "每日_阿里妈妈", "其他任务"])
        page.rpa.search.setText("生意")
        page.rpa.select_visible()
        self.assertEqual(page.selected_rpa(), ["每日_生意参谋"])
        page.rpa.search.setText("阿里")
        page.rpa.select_visible()
        self.assertEqual(page.selected_rpa(), ["每日_生意参谋", "每日_阿里妈妈"])
        page.rpa.search.setText("不存在")
        self.assertTrue(all(page.rpa.list.item(i).isHidden() for i in range(page.rpa.list.count())))
        self.assertEqual(len(page.selected_rpa()), 2)
        page.rpa.set_names(["每日_生意参谋", "每日_阿里妈妈", "其他任务"])
        self.assertEqual(len(page.selected_rpa()), 2)
        for mode in (0, 1, 2):
            page.mode.setCurrentIndex(mode)
            self.assertEqual(len(page.selected_rpa()), 2)
        args = page.query_arguments(date(2026, 11, 1), date(2026, 11, 30), page.selected_rpa())
        self.assertEqual(args.count("--rpa"), 2)
        page.rpa.clear_selection(); self.assertEqual(page.selected_rpa(), [])
        page.close()

    def test_six_week_month_keeps_last_day_and_full_cell_height(self):
        page = StatisticsPage(Host()); page.resize(850, 700); page.show()
        page.calendar_loaded(calculate([], {}, {}, "2021-05-01", "2021-05-31"))
        self.app.processEvents()
        self.assertEqual(page.calendar.rowCount(), 6)
        cell = page.calendar.item(5, 0)
        self.assertTrue(cell.text().startswith("31\n"))
        self.assertGreaterEqual(page.calendar.rowHeight(5), page.calendar.fontMetrics().lineSpacing() * 2 + 18)
        self.assertGreaterEqual(page.calendar.height(), sum(page.calendar.rowHeight(r) for r in range(6)) + page.calendar.horizontalHeader().height())
        page.close()

    def test_rules_save_does_not_touch_monitor_settings(self):
        host = Host(); page = StatisticsRulesPage(host)
        page.loaded({"exclude_loops": False, "stopped_as_failure": False, "retry_mode": "attempts"})
        self.assertFalse(page.advanced.isChecked())
        page.loops.setChecked(True); page.advanced.setChecked(True); page.retry.setCurrentIndex(1); page.save()
        self.assertEqual(host.commands[0][0][0], "statistics-rules-save")
        self.assertIn('"exclude_loops": true', host.commands[0][0][1])
        self.assertIn('"exclude_advanced": true', host.commands[0][0][1])
        page.close()
