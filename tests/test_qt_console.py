import unittest
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from datetime import datetime
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QApplication, QPushButton, QMessageBox
from app.qt_console import CliWorker, MainWindow, HandlingUpdateQueue, calculate_next_due, display_row, parse_local_time, should_start_scheduled_scan

REAL_RUN_CLI = MainWindow.run_cli


class QtConsoleLogicTests(unittest.TestCase):
    def test_next_due_advances_to_next_frequency_slot(self):
        settings = {"start_time": "08:00", "end_time": "17:30", "frequency_minutes": 10}
        self.assertEqual(
            calculate_next_due(datetime(2026, 9, 20, 14, 40, 1), settings),
            datetime(2026, 9, 20, 14, 50),
        )

    def test_next_due_rolls_to_tomorrow_after_window(self):
        settings = {"start_time": "08:00", "end_time": "17:30", "frequency_minutes": 10}
        self.assertEqual(
            calculate_next_due(datetime(2026, 9, 20, 17, 31), settings),
            datetime(2026, 9, 21, 8, 0),
        )

    def test_due_scan_is_blocked_only_by_another_scan(self):
        settings = {"paused": False}
        due = datetime(2026, 9, 20, 14, 40)
        now = datetime(2026, 9, 20, 14, 40, 1)
        self.assertTrue(should_start_scheduled_scan(now, settings, due, False))
        self.assertFalse(should_start_scheduled_scan(now, settings, due, True))

    def test_paused_or_future_scan_does_not_start(self):
        due = datetime(2026, 9, 20, 14, 50)
        now = datetime(2026, 9, 20, 14, 40)
        self.assertFalse(should_start_scheduled_scan(now, {"paused": False}, due, False))
        self.assertFalse(should_start_scheduled_scan(now, {"paused": True}, now, False))

    def test_handling_updates_are_serial_and_same_job_is_coalesced(self):
        queue = HandlingUpdateQueue()
        queue.enqueue("one", "resolved")
        queue.enqueue("two", "resolved")
        self.assertEqual(queue.take_next(), ("one", "resolved"))
        queue.enqueue("two", "ignored")
        self.assertIsNone(queue.take_next())
        queue.complete()
        self.assertEqual(queue.take_next(), ("two", "ignored"))
        queue.complete()
        self.assertFalse(queue.has_work())

    def test_ai_column_uses_analysis_summary(self):
        row = display_row(
            {
                "job": {"jobUuid": "one", "taskName": "任务"},
                "aiState": "done",
                "analysis": {"summary": "这是完整的 AI 分析结论"},
            },
            True,
        )
        self.assertEqual(row["ai_result"], "这是完整的 AI 分析结论")

    def test_last_scan_timestamp_is_converted_to_local_naive_time(self):
        parsed = parse_local_time("2026-09-20T14:40:14+08:00")
        self.assertIsNotNone(parsed)
        self.assertIsNone(parsed.tzinfo)


class HandlingResponseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.commands = []
        cli = patch.object(MainWindow, "run_cli", autospec=True,
                           side_effect=lambda window, args, success, label, on_error=None:
                           self.commands.append((args, success, on_error)))
        tray = patch.object(MainWindow, "_build_tray")
        cli.start()
        tray.start()
        self.addCleanup(cli.stop)
        self.addCleanup(tray.stop)
        self.window = MainWindow()
        self.window.scheduler.stop()
        self.window.records_loaded([
            {"job": {"jobUuid": job, "taskName": job, "statusCn": "异常"},
             "handlingStatus": "pending", "needsAttention": True}
            for job in ("one", "two")
        ])
        self.commands.clear()
        self.addCleanup(self.dispose_window)

    def dispose_window(self):
        self.window.exit_requested = True
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_two_clicks_save_serially_without_rebuilding_table(self):
        window = self.window
        first_controls = window.table.cellWidget(0, 7)
        second_controls = window.table.cellWidget(1, 7)
        with patch.object(window, "render_rows", wraps=window.render_rows) as render:
            window.set_handling_status("one", "resolved")
            window.set_handling_status("two", "ignored")
            self.assertEqual(len(self.commands), 1)
            self.commands[0][1]({"ok": True})
            self.app.processEvents()
            self.assertEqual(len(self.commands), 2)
            self.commands[1][1]({"ok": True})
            render.assert_not_called()
        self.assertEqual([command[0][0] for command in self.commands], ["handle", "handle"])
        self.assertIs(window.table.cellWidget(0, 7), first_controls)
        self.assertIs(window.table.cellWidget(1, 7), second_controls)
        self.assertEqual(window.selected_row()["job_uuid"], "two")
        self.assertEqual([row["handling"] for row in window.rows], ["resolved", "ignored"])
        self.assertEqual(window.attention_value.text(), "0")
        self.assertEqual(window.table.rowCount(), 2)

    def test_loop_threshold_load_save_and_batch_confirm(self):
        import json
        self.window.settings_loaded({"loop_error_threshold": 8})
        self.assertEqual(self.window.loop_threshold.value(), 8)
        self.window.loop_threshold.setValue(12)
        self.commands.clear()
        self.window.save_settings()
        self.assertEqual(json.loads(self.commands[0][0][1])["loop_error_threshold"], 12)
        self.commands.clear()
        self.window.ignore_loops_button.click()
        self.window.ignore_loops_button.click()
        self.assertEqual(len(self.commands), 1)
        self.assertEqual(self.commands[0][0], ["ignore-loops"])
        with patch("app.qt_console.QMessageBox.question", return_value=QMessageBox.Yes):
            self.commands[0][1]({"count": 25, "revision": "version"})
        self.assertEqual(self.commands[1][0], ["ignore-loops", "--expected", "version"])
        self.commands[1][1]({"changed": 25})
        self.assertTrue(self.window.ignore_loops_button.isEnabled())
        self.assertFalse(self.window.bulk_loop_in_progress)

    def test_cancelled_or_failed_loop_batch_restores_controls_without_apply(self):
        self.window.ignore_pending_loops()
        with patch("app.qt_console.QMessageBox.question", return_value=QMessageBox.No):
            self.commands[0][1]({"count": 25, "revision": "version"})
        self.assertEqual(len(self.commands), 1)
        self.assertTrue(self.window.table.isEnabled())
        self.window.ignore_pending_loops()
        self.commands[-1][2]("write failed")
        self.assertFalse(self.window.bulk_loop_in_progress)
        self.assertTrue(self.window.ignore_loops_button.isEnabled())

    def test_failed_save_restores_button_and_keeps_confirmed_state(self):
        controls = self.window.table.cellWidget(0, 7)
        button = controls.findChild(QPushButton, "ResolveAction")
        button.click()
        self.assertTrue(button.isChecked())
        with patch("app.qt_console.QMessageBox.warning") as warning:
            self.commands[0][2]("本地保存失败")
            warning.assert_called_once()
        self.assertFalse(button.isChecked())
        self.assertEqual(self.window.rows[0]["handling"], "pending")
        self.assertFalse(self.window.handling_updates.has_work())

    def test_undo_redo_restore_saved_states_and_rebase_same_record_revision(self):
        window = self.window
        for value, version in (("resolved", "v1"), ("ignored", "v2")):
            window.set_handling_status("one", value)
            self.commands[-1][1]({"ok": True, "handlingUpdatedAt": version})
        for direction, value, version in (("undo", "resolved", "v3"), ("undo", "pending", "v4"),
                                          ("redo", "resolved", "v5"), ("redo", "ignored", "v6")):
            window.replay_handling(direction)
            command = self.commands[-1]
            self.assertIn("--expected-updated-at", command[0])
            self.assertEqual(command[0][-1], {"v3": "v2", "v4": "v3", "v5": "v4", "v6": "v5"}[version])
            self.assertFalse(window.undo_action.isEnabled())
            command[1]({"ok": True, "handlingUpdatedAt": version})
            self.assertEqual(window.rows[0]["handling"], value)
        self.assertFalse(window.redo_action.isEnabled())

    def test_history_waits_for_pending_saves_and_failed_undo_can_be_retried(self):
        window = self.window
        window.set_handling_status("one", "resolved")
        self.assertFalse(window.undo_action.isEnabled())
        window.replay_handling("undo")
        self.assertEqual(len(self.commands), 1)
        self.commands[-1][1]({"ok": True, "handlingUpdatedAt": "v1"})
        window.replay_handling("undo")
        with patch("app.qt_console.QMessageBox.warning"):
            self.commands[-1][2]("write failed")
        self.assertEqual(window.rows[0]["handling"], "resolved")
        self.assertTrue(window.undo_action.isEnabled())
        self.assertFalse(window.redo_action.isEnabled())

    def test_new_manual_change_clears_redo_and_refresh_revision_blocks_stale_history(self):
        window = self.window
        window.set_handling_status("one", "resolved")
        self.commands[-1][1]({"ok": True, "handlingUpdatedAt": "v1"})
        window.replay_handling("undo")
        self.commands[-1][1]({"ok": True, "handlingUpdatedAt": "v2"})
        self.assertTrue(window.redo_action.isEnabled())
        window.set_handling_status("two", "ignored")
        self.commands[-1][1]({"ok": True, "handlingUpdatedAt": "v3"})
        self.assertFalse(window.redo_action.isEnabled())
        window.row_by_id["two"]["raw"]["handlingUpdatedAt"] = "external-change"
        window.update_handling_history_actions()
        self.assertFalse(window.undo_action.isEnabled())

    def test_keyboard_shortcuts_undo_and_both_redo_combinations(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        window = self.window
        window.show()
        window.activateWindow()
        window.table.setFocus()
        self.app.processEvents()
        window.set_handling_status("one", "resolved")
        self.commands[-1][1]({"ok": True})
        for key, modifiers, expected in ((Qt.Key_Z, Qt.ControlModifier, "pending"),
                                         (Qt.Key_Y, Qt.ControlModifier, "resolved"),
                                         (Qt.Key_Z, Qt.ControlModifier, "pending"),
                                         (Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier, "resolved")):
            before = len(self.commands)
            QTest.keyClick(window.table, key, modifiers)
            self.app.processEvents()
            self.assertEqual(len(self.commands), before + 1)
            self.commands[-1][1]({"ok": True})
            self.assertEqual(window.rows[0]["handling"], expected)

    def test_text_input_undo_does_not_trigger_handling_undo(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        window = self.window
        window.show()
        window.activateWindow()
        window.set_handling_status("one", "resolved")
        self.commands[-1][1]({"ok": True})
        window.search.setFocus()
        QTest.keyClicks(window.search, "one")
        self.app.processEvents()
        count = len(self.commands)
        QTest.keyClick(window.search, Qt.Key_Z, Qt.ControlModifier)
        self.app.processEvents()
        self.assertEqual(window.search.text(), "")
        self.assertEqual(len(self.commands), count)
        self.assertEqual(window.rows[0]["handling"], "resolved")

    def test_history_uses_actual_persisted_previous_state(self):
        self.window.set_handling_status("one", "resolved")
        self.commands[-1][1]({"ok": True, "previousHandlingStatus": "ignored", "handlingUpdatedAt": "v1"})
        self.window.replay_handling("undo")
        self.assertEqual(self.commands[-1][0][4], "ignored")

    def test_newer_same_row_click_remains_visible_until_saved(self):
        self.window.set_handling_status("one", "resolved")
        self.window.set_handling_status("one", "ignored")
        self.commands[0][1]({"ok": True})
        controls = self.window.table.cellWidget(0, 7)
        self.assertTrue(controls.findChild(QPushButton, "IgnoreAction").isChecked())
        self.assertFalse(controls.findChild(QPushButton, "ResolveAction").isChecked())
        self.app.processEvents()
        self.commands[1][1]({"ok": True})
        self.assertEqual(self.window.rows[0]["handling"], "ignored")

    def test_rapid_alternating_buttons_keep_only_latest_choice_checked(self):
        controls = self.window.table.cellWidget(0, 7)
        resolved = controls.findChild(QPushButton, "ResolveAction")
        ignored = controls.findChild(QPushButton, "IgnoreAction")
        resolved.click()
        ignored.click()
        self.assertFalse(resolved.isChecked())
        self.assertTrue(ignored.isChecked())
        resolved.click()
        self.assertTrue(resolved.isChecked())
        self.assertFalse(ignored.isChecked())
        self.assertEqual(self.window.handling_updates.pending["one"], "resolved")
        self.commands[0][1]({"ok": True})
        self.app.processEvents()
        self.assertTrue(resolved.isChecked())
        self.commands[1][1]({"ok": True})
        self.assertEqual(self.window.rows[0]["handling"], "resolved")

    def test_rebuild_during_save_keeps_latest_pending_button_choice(self):
        self.window.set_handling_status("one", "resolved")
        self.window.set_handling_status("one", "ignored")
        self.window.search.setText("one")
        controls = self.window.table.cellWidget(0, 7)
        self.assertFalse(controls.findChild(QPushButton, "ResolveAction").isChecked())
        self.assertTrue(controls.findChild(QPushButton, "IgnoreAction").isChecked())

    def test_late_callback_cannot_complete_another_row_save(self):
        self.window.set_handling_status("one", "resolved")
        self.window.set_handling_status("two", "ignored")
        callback = self.commands[0][1]
        callback({"ok": True})
        self.app.processEvents()
        callback({"ok": True})
        self.assertEqual(self.window.handling_updates.active, ("two", "ignored"))
        self.commands[1][1]({"ok": True})
        self.assertEqual(self.window.rows[1]["handling"], "ignored")

    def test_unhandled_gui_exception_has_safe_diagnostic_and_visible_reference(self):
        import json
        from rpa_monitor import storage
        from app.qt_console import install_gui_exception_handler
        with tempfile.TemporaryDirectory() as folder, patch.object(storage, "DATA_DIR", Path(folder)), patch("app.qt_console.QMessageBox.warning") as warning:
            previous = install_gui_exception_handler(self.window)
            try:
                try:
                    raise RuntimeError("synthetic-sensitive-message")
                except RuntimeError:
                    sys.excepthook(*sys.exc_info())
            finally:
                sys.excepthook = previous
            raw = Path(folder, "operation_errors.ndjson").read_text()
            entry = json.loads(raw)
            self.assertEqual(entry["source"], "gui:callback")
            self.assertNotIn("synthetic-sensitive-message", raw)
            self.assertIn(entry["id"], warning.call_args.args[-1])

    def test_real_cli_rapid_clicks_persist_latest_choices_without_exceptions(self):
        import json
        rows = [{"job": {"jobUuid": str(i), "taskName": str(i), "statusCn": "异常"},
                 "handlingStatus": "pending", "needsAttention": True} for i in range(35)]
        self.window.records_loaded(rows)
        exceptions, errors = [], []
        real_spawn = subprocess.Popen
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "anomalies.ndjson"
            target.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            bootstrap = "import sys; from pathlib import Path; from rpa_monitor import storage,cli; storage.DATA_DIR=Path(sys.argv[1]); storage.ensure_layout=lambda:None; sys.exit(cli.main(sys.argv[2:]))"

            def spawn(command, **kwargs):
                if "rpa_monitor.cli" in command:
                    arguments = command[command.index("rpa_monitor.cli") + 1:]
                    command = [sys.executable, "-c", bootstrap, folder, *arguments]
                return real_spawn(command, **kwargs)

            with patch.object(self.window, "run_cli", side_effect=lambda *a, **k: REAL_RUN_CLI(self.window, *a, **k)), patch("app.qt_console.subprocess.Popen", side_effect=spawn), patch("app.qt_console.QMessageBox.warning", side_effect=lambda *a: errors.append(a[-1])), patch.object(sys, "excepthook", side_effect=lambda *a: exceptions.append(a[0].__name__)):
                try:
                    for round_number in range(8):
                        for i in range(35):
                            controls = self.window.table.cellWidget(i, 7)
                            controls.findChild(QPushButton, "ResolveAction" if round_number % 2 == 0 else "IgnoreAction").click()
                        self.app.processEvents()
                    deadline = time.monotonic() + 25
                    while (self.window.handling_updates.has_work() or self.window.workers) and time.monotonic() < deadline:
                        self.app.processEvents()
                        time.sleep(0.005)
                    self.assertFalse(self.window.handling_updates.has_work())
                    self.assertFalse(self.window.workers)
                    self.assertEqual(errors, [])
                    self.assertEqual(exceptions, [])
                    saved = [json.loads(line) for line in target.read_text().splitlines()]
                    self.assertEqual(len(saved), 35)
                    self.assertEqual({row["handlingStatus"] for row in saved}, {"ignored"})
                    self.assertEqual({row["handling"] for row in self.window.rows}, {"ignored"})
                    for action in (self.window.undo_action, self.window.redo_action):
                        self.assertTrue(action.isEnabled())
                        action.trigger()
                        deadline = time.monotonic() + 5
                        while (self.window.handling_updates.has_work() or self.window.workers) and time.monotonic() < deadline:
                            self.app.processEvents()
                            time.sleep(0.005)
                        self.assertFalse(self.window.handling_updates.has_work())
                        self.assertFalse(self.window.workers)
                    saved = [json.loads(line) for line in target.read_text().splitlines()]
                    self.assertEqual({row["handlingStatus"] for row in saved}, {"ignored"})
                    self.assertEqual(errors, [])
                finally:
                    self.window.handling_updates.pending.clear()
                    for _, worker, _ in tuple(self.window.workers):
                        worker.request_stop()
                    deadline = time.monotonic() + 8
                    while self.window.workers and time.monotonic() < deadline:
                        self.app.processEvents()
                        time.sleep(0.01)

    def test_refresh_is_deferred_and_stale_result_cannot_replace_rows(self):
        self.window.set_handling_status("one", "resolved")
        self.window.refresh_records()
        self.assertEqual(len(self.commands), 1)
        self.window.refresh_in_progress = True
        self.window.records_loaded([], "attention", 0)
        self.assertEqual(len(self.window.rows), 2)
        self.commands[0][1]({"ok": True})
        self.assertEqual(self.commands[1][0], ["data", "--view", "attention", "--recent-days", "7"])
        self.assertEqual(self.window.rows[0]["handling"], "resolved")

    def test_clicking_selected_row_does_not_reload_screenshot(self):
        self.window.select_job("one")
        with patch.object(self.window, "set_screenshot") as screenshot:
            self.window.set_handling_status("one", "resolved")
            screenshot.assert_not_called()

    def test_sync_button_and_refresh_have_distinct_tooltips(self):
        self.assertIn("本地记录", self.window.refresh_button.toolTip())
        self.assertIn("全量补查", self.window.sync_button.toolTip())
        self.window.sync_button.click()
        self.window.sync_button.click()
        self.assertEqual([c[0] for c in self.commands], [["sync"]])
        self.assertFalse(self.window.scan_button.isEnabled())
        self.commands[0][1]({"recoverySync": {"eligible": 2, "resolved": 1, "queryFailed": 1}})
        self.assertTrue(self.window.sync_button.isEnabled())
        self.assertTrue(self.window.scan_button.isEnabled())
        self.assertEqual(self.commands[-1][0][0], "data")
        self.assertIn("查询失败 1", self.window.sync_button.toolTip())

    def test_sync_failure_restores_button_and_scan_cannot_overlap(self):
        self.window.manual_sync()
        self.window.manual_scan()
        self.window.next_due = datetime.now()
        self.window.on_schedule_tick()
        self.assertEqual(len(self.commands), 1)
        self.commands[0][2]("offline")
        self.assertTrue(self.window.sync_button.isEnabled())
        self.assertFalse(self.window.sync_in_progress)
        self.assertIn("同步失败", self.window.subtitle.text())
        self.window.scan_in_progress = True
        self.window.manual_sync()
        self.assertEqual(len(self.commands), 1)

    def test_configurable_recovery_limit_loads_and_saves(self):
        self.window.settings_loaded({"recovery_batch_size": 125})
        self.assertEqual(self.window.recovery_batch.value(), 125)
        self.window.recovery_batch.setValue(30)
        self.commands.clear()
        self.window.save_settings()
        import json
        self.assertEqual(json.loads(self.commands[0][0][1])["recovery_batch_size"], 30)

    def test_sidebar_exit_and_stuck_queue_have_bounded_shutdown(self):
        self.window.tray = Mock()
        self.window.handling_updates.enqueue("one", "resolved")
        self.window.force_exit_callback = Mock()
        self.window.exit_button.click()
        self.assertTrue(self.window.exit_requested)
        self.assertTrue(self.window.exit_timer.isActive())
        self.assertFalse(self.window.exit_button.isEnabled())
        self.window.tray.hide.assert_not_called()
        with patch("app.qt_console.time.monotonic", return_value=self.window.exit_deadline + 1):
            self.window._finish_exit_when_idle()
        self.window.force_exit_callback.assert_called_once_with()
        self.assertFalse(self.window.exit_timer.isActive())

    def test_exit_stops_scheduler_cancels_worker_and_prevents_new_work(self):
        window = self.window
        window.tray = Mock()
        worker = Mock(arguments=["scan"])
        window.workers.add((None, worker, None))
        window.scheduler.start()
        window.refresh_requested = True
        with patch("app.qt_console.QApplication.quit") as quit_app:
            window.exit_application()
            self.assertFalse(window.scheduler.isActive())
            self.assertFalse(window.refresh_requested)
            worker.request_stop.assert_called_once_with(0)
            window.on_schedule_tick()
            window.refresh_records()
            self.assertEqual(self.commands, [])
            quit_app.assert_not_called()
            window.workers.clear()
            window._finish_exit_when_idle()
            quit_app.assert_called_once()

    def test_exit_waits_for_qthread_and_suppresses_shutdown_dialogs(self):
        window = self.window
        window.tray = Mock()
        success = Mock()
        failure = Mock()
        with patch("app.qt_console.QApplication.quit") as quit_app:
            REAL_RUN_CLI(window, ["status"], success, "隔离退出测试", failure)
            window.exit_application()
            deadline = time.monotonic() + 5
            while window.workers and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            self.assertFalse(window.workers)
            self.assertEqual(window.busy_count, 0)
            success.assert_not_called()
            failure.assert_not_called()
            self.assertTrue(quit_app.called)


class WorkerShutdownTests(unittest.TestCase):
    def test_managed_process_preserves_utf8_output(self):
        real_spawn = subprocess.Popen
        worker = CliWorker(["status"])
        results = []
        errors = []
        worker.finished.connect(results.append)
        worker.failed.connect(errors.append)

        def spawn(command, **kwargs):
            return real_spawn([sys.executable, "-c", "print('{\"message\":\"中文订单\"}')"], **kwargs)

        with patch("app.qt_console.subprocess.Popen", side_effect=spawn):
            worker.run()
        self.assertEqual(errors, [])
        self.assertEqual(results, [{"message": "中文订单"}])

    def test_cancel_before_start_does_not_spawn_process(self):
        worker = CliWorker(["scan"])
        worker.request_stop()
        with patch("app.qt_console.subprocess.Popen") as spawn:
            worker.run()
            spawn.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows process-tree cancellation")
    def test_cancel_stops_real_isolated_python_child_and_grandchild(self):
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        real_spawn = subprocess.Popen
        spawned = []
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "child.pid"
            program = (
                "import subprocess,sys,time; from pathlib import Path; "
                "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
                f"Path({str(marker)!r}).write_text(str(child.pid)); time.sleep(60)"
            )

            def spawn(command, **kwargs):
                if "rpa_monitor.cli" in command:
                    process = real_spawn([sys.executable, "-c", program], **kwargs)
                    spawned.append(process)
                    return process
                return real_spawn(command, **kwargs)

            worker = CliWorker(["scan"])
            runner = threading.Thread(target=worker.run)
            child_handle = None
            with patch("app.qt_console.subprocess.Popen", side_effect=spawn):
                try:
                    runner.start()
                    deadline = time.monotonic() + 5
                    while not marker.exists() and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(marker.exists())
                    pid = int(marker.read_text())
                    child_handle = kernel.OpenProcess(0x1000, False, pid)
                    self.assertTrue(child_handle)
                    worker.request_stop()
                    runner.join(8)
                    self.assertFalse(runner.is_alive())
                    self.assertIsNotNone(spawned[0].poll())
                    exit_code = wintypes.DWORD()
                    self.assertTrue(kernel.GetExitCodeProcess(child_handle, ctypes.byref(exit_code)))
                    self.assertNotEqual(exit_code.value, 259)
                finally:
                    worker.request_stop()
                    if spawned and spawned[0].poll() is None:
                        CliWorker.stop_process(spawned[0])
                    runner.join(8)
                    if child_handle:
                        kernel.CloseHandle(child_handle)


if __name__ == "__main__":
    unittest.main()
