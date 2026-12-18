import os
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from unittest.mock import Mock, patch

from rpa_monitor.timeout_batch import Target
from rpa_monitor.timeout_suggestions import Sample, Stopped, Suggestion
from test_plan_timeout import fixture
from test_timeout_suggestions import NOW, evidence


class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from app.plan_timeout_page import PlanTimeoutPage
        self.page = PlanTimeoutPage()
        self.enabled = {**fixture(), "enabled": True, "name": "启用甲"}
        self.disabled = {**fixture(), "scheduleUuid": "disabled", "name": "停用乙"}
        self.page.apply_plans({"test-plan": self.enabled, "disabled": self.disabled}, [])
        self.samples = [Sample(str(i), str(i), NOW, NOW, NOW + timedelta(minutes=16)) for i in range(5)]

    def tearDown(self):
        self.page.shutdown()
        self.page.deleteLater()
        self.app.processEvents()

    def test_console_reconnect_keeps_scan_and_schedules_automatic_resume(self):
        key = Target("test-plan")
        scan = Mock()
        self.page.sample_scan = scan
        self.page.sample_fields = {key: "等待"}
        self.page.cache.set("old-synthetic-token", None)
        self.page.active_step, self.page.busy = "history", True
        with patch.object(self.page, "connect_browser") as wait_for_login:
            self.page.handle("expired", ())
        wait_for_login.assert_called_once()
        self.assertIs(self.page.sample_scan, scan)
        self.assertFalse(self.page.cache.get())
        self.page.handle("finished", (False,))
        bridge = Mock()
        bridge.result.return_value = {"session": {"token": "new-synthetic-token"}}
        self.page.bridge = bridge
        with patch.object(self.page, "start_generation") as start:
            self.page.poll()
        start.assert_called_once_with([self.page.by_target[key]], verify_login=True)
        self.assertIs(self.page.sample_scan, scan)
        self.assertEqual(self.page.cache.get(), "new-synthetic-token")

    def test_automatic_plugin_reads_without_token_retries_and_cannot_write(self):
        from rpa_monitor.plan_browser_bridge import BrowserUnavailable
        page = self.page
        page.update_actions()
        self.assertTrue(page.refresh.isEnabled())
        reader = self.enterContext(patch("app.plan_timeout_page.ReadBridge"))
        self.enterContext(patch("app.plan_timeout_page.BrowserReadSession"))
        load = self.enterContext(patch("app.plan_timeout_page.read_plans",
            side_effect=[BrowserUnavailable("manual"), ({"test-plan": self.enabled}, [])]))
        page.refresh.click()
        self.drain_read()
        self.assertEqual(page.waiting_step, "plans")
        self.assertGreater(page.retry_at, 0)
        page.retry_at = monotonic() - 1
        page.poll()
        self.drain_read()
        self.assertEqual(load.call_count, 2)
        self.assertEqual(reader.return_value.close.call_count, 2)
        self.assertTrue(page.browser_inventory and page.inventory_valid)
        self.assertFalse(page.cache.get() or page.read_cache.get())
        self.assertEqual(page.retry_until, 0)
        page.cache.set("other-manual-session", None)
        page.update_actions()
        self.assertFalse(page.preview_button.isEnabled())
        self.assertFalse(page.run(Mock(), write=True))

    def test_plugin_wait_stops_and_does_not_reopen_on_cancel(self):
        page = self.page
        page.active_step, page.browser_reading = "history", True
        page.handle("browser_offline", ())
        page.handle("finished", (False,))
        self.assertEqual(page.waiting_step, "history")
        self.assertGreater(page.retry_until, monotonic())
        page.stop_step()
        with patch.object(page, "start_generation") as resume:
            page.poll()
        resume.assert_not_called()
        self.assertEqual((page.retry_until, page.retry_at), (0, 0))

    def test_automatic_history_resume_rechecks_plan_and_preserves_scan(self):
        from rpa_monitor.plan_timeout import LoginExpired
        page = self.page
        page.browser_inventory = True
        reader = self.enterContext(patch("app.plan_timeout_page.ReadBridge"))
        listing = self.enterContext(patch("app.plan_timeout_page.BrowserReadSession.iter_plans"))
        read = self.enterContext(patch("app.plan_timeout_page.BrowserReadSession.read"))
        key = Target("test-plan")
        scan = Mock(samples={key: self.samples}, checkpoint_warning=False)
        plan = self.enabled
        self.enterContext(patch("app.plan_timeout_page.new_history_scan", return_value=scan))
        collect = self.enterContext(patch("app.plan_timeout_page.collect_history",
            side_effect=[LoginExpired(), {key: 30}]))
        listing.return_value = [({"uuid":"test-plan", "name":plan["name"]}, True)]
        read.return_value = plan
        page.start_generation([page.by_target[key]])
        self.drain_read()
        self.assertEqual(page.waiting_step, "history")
        page.retry_at = monotonic() - 1
        page.poll()
        self.drain_read()
        self.assertEqual(collect.call_count, 2)
        self.assertIs(collect.call_args.args[0], scan)
        self.assertTrue(page.sample_complete)
        self.assertEqual(reader.return_value.close.call_count, 2)
        self.assertEqual(read.call_count, 2)

    def pair_reader(self):
        bridge = Mock(watch_id="test-watch")
        bridge.result.return_value = None
        with patch("app.plan_timeout_page.PlanBrowserBridge", return_value=bridge) as create:
            self.page.connect_browser()
        self.assertTrue(create.call_args.args[0]["allowReadRenewal"])
        self.page.accept_connection({"session": {"token": "synthetic-a"}})
        self.assertTrue(self.page.paired)
        return bridge

    def drain_read(self):
        deadline = monotonic() + 5
        while self.page.busy:
            self.page.poll()
            self.assertLess(monotonic(), deadline)
            sleep(.002)
        self.page.poll()

    def test_first_step_and_history_can_each_renew_without_new_click_or_write_access(self):
        from rpa_monitor.plan_timeout import LoginExpired
        bridge = self.pair_reader()
        plan = self.enabled
        key = Target("test-plan")
        scan = Mock(samples={key: self.samples}, checkpoint_warning=False)
        session = self.enterContext(patch("app.plan_timeout_page.ConsoleSession")).return_value
        session.iter_plans.return_value = [({"uuid": "test-plan", "name": self.enabled["name"]}, True)]
        session.read.return_value = plan
        load = self.enterContext(patch("app.plan_timeout_page.read_plans",
            side_effect=[LoginExpired(), ({"test-plan": plan}, [])]))
        self.enterContext(patch("app.plan_timeout_page.new_history_scan", return_value=scan))
        collect = self.enterContext(patch("app.plan_timeout_page.collect_history",
            side_effect=[LoginExpired(), {key: 30}]))
        self.page.load_plans()
        self.drain_read()
        self.assertEqual(self.page.waiting_step, "plans")
        self.assertFalse(self.page.cache.get())
        bridge.result.side_effect = [{"session": {"token": "synthetic-b"}}, None]
        self.page.poll()
        bridge.result.side_effect = None
        self.drain_read()
        self.assertEqual(load.call_count, 2)
        self.assertTrue(self.page.inventory_valid)
        self.assertFalse(self.page.preview_button.isEnabled())
        self.assertFalse(self.page.run(Mock(), write=True))
        self.assertEqual(self.page.read_cache.get(), "synthetic-b")
        self.page.start_generation([self.page.by_target[key]])
        self.drain_read()
        self.assertEqual(self.page.waiting_step, "history")
        bridge.result.return_value = {"session": {"token": "synthetic-c"}}
        self.page.poll()
        bridge.result.return_value = None
        self.drain_read()
        self.assertEqual(bridge.request_renewal.call_count, 2)
        self.assertIs(collect.call_args_list[0].args[0], collect.call_args_list[1].args[0])
        session.read.assert_called_once_with("test-plan")
        self.assertTrue(self.page.sample_complete)
        self.assertFalse(self.page.read_token())
        self.assertIsNone(self.page.bridge)
        session.submit_update.assert_not_called()

    def test_changed_plan_on_renewal_stops_without_collecting_or_sending_to_ai(self):
        bridge = self.pair_reader()
        key = Target("test-plan")
        self.page.sample_scan = Mock()
        self.page.sample_fields = {key: "等待"}
        self.page.continuing = self.page.continue_ai = True
        self.page.wait_for_authorization("history")
        session = self.enterContext(patch("app.plan_timeout_page.ConsoleSession")).return_value
        session.iter_plans.return_value = [({"uuid": "test-plan", "name": self.enabled["name"]}, True)]
        session.read.return_value = {**self.enabled, "enabled": False}
        collect = self.enterContext(patch("app.plan_timeout_page.collect_history"))
        analyze = self.enterContext(patch("app.plan_timeout_page.analyze_formulas"))
        self.enterContext(patch("app.plan_timeout_page.record_diagnostic", return_value="test"))
        bridge.result.return_value = {"session": {"token": "synthetic-b"}}
        self.page.poll()
        bridge.result.return_value = None
        self.drain_read()
        self.assertIn("计划已变化", self.page.history_label.text())
        self.assertFalse(self.page.inventory_valid)
        self.assertFalse(self.page.read_token())
        self.assertIsNone(self.page.bridge)
        collect.assert_not_called()
        analyze.assert_not_called()

    def test_renewal_blocks_ambiguous_plan_names_before_loading_history(self):
        bridge = self.pair_reader()
        key = Target("test-plan")
        self.page.sample_scan = Mock()
        self.page.sample_fields = {key: "等待"}
        self.page.wait_for_authorization("history")
        session = self.enterContext(patch("app.plan_timeout_page.ConsoleSession")).return_value
        session.iter_plans.return_value = [({"uuid": uid, "name": self.enabled["name"]}, True)
                                           for uid in ("test-plan", "new-duplicate")]
        collect = self.enterContext(patch("app.plan_timeout_page.collect_history"))
        self.enterContext(patch("app.plan_timeout_page.record_diagnostic", return_value="test"))
        bridge.result.return_value = {"session": {"token": "synthetic-b"}}
        self.page.poll()
        bridge.result.return_value = None
        self.drain_read()
        self.assertIn("同名计划范围已变化", self.page.history_label.text())
        session.read.assert_not_called()
        collect.assert_not_called()
        self.assertIsNone(self.page.bridge)

    def test_repeated_401_stops_after_two_unverified_renewals(self):
        bridge = self.pair_reader()
        from rpa_monitor.plan_timeout import LoginExpired
        load = self.enterContext(patch("app.plan_timeout_page.read_plans", side_effect=LoginExpired()))
        self.page.load_plans()
        self.drain_read()
        for value in ("synthetic-b", "synthetic-c"):
            bridge.result.return_value = {"session": {"token": value}}
            self.page.poll()
            bridge.result.return_value = None
            self.drain_read()
        self.assertEqual(load.call_count, 3)
        self.assertEqual(bridge.request_renewal.call_count, 2)
        self.assertIsNone(self.page.bridge)
        self.assertFalse(self.page.read_token())
        self.assertIn("更新两次", self.page.connection.text())

    def test_stop_and_timeout_close_pair_without_discarding_history(self):
        bridge = self.pair_reader()
        self.page.sample_scan = scan = Mock()
        self.page.wait_for_authorization("history")
        self.page.deadline = monotonic() - 1
        self.page.poll()
        bridge.close.assert_called_once()
        self.assertEqual(self.page.waiting_step, "history")
        self.assertTrue(self.page.cancel_button.isEnabled())
        self.page.cancel_button.click()
        self.assertFalse(self.page.waiting_step)
        self.assertIs(self.page.sample_scan, scan)
        self.assertFalse(self.page.read_token())

    def prepare_adoption(self):
        page = self.page
        wait, run = Target("test-plan"), Target("test-plan", "test-app")
        for target, minutes in ((wait, 30), (run, 80)):
            page.apply_formula(target, Suggestion(minutes, self.samples, 30, "", {}, NOW), True)
            page.handle("ai", (target, minutes + 5, "测试依据"))
        page.update_actions()
        return page.by_target[wait], page.by_target[run]

    def test_checkbox_exclusions_are_never_reselected_by_adoption(self):
        from PySide6.QtCore import Qt
        page = self.page
        wait, run = self.prepare_adoption()
        for field in (wait, run):
            page.rows[id(field)].setSelected(True)
            page.rows[id(field)].setCheckState(0, Qt.Unchecked)
        self.assertFalse(page.plan_buttons["test-plan"].isEnabled())
        self.assertFalse(page.adopt_button.isEnabled())
        page.adopt_plan("test-plan")
        page.adopt()
        self.assertEqual(page.preview_changes(), ([], 0))
        page.rows[id(run)].setCheckState(0, Qt.Checked)
        self.assertTrue(page.plan_buttons["test-plan"].isEnabled())
        page.plan_buttons["test-plan"].click()
        self.assertEqual((wait.checked, wait.text, wait.edited), (False, "30", False))
        self.assertEqual((run.checked, run.text, run.edited), (True, "85", True))
        self.assertEqual([c.target for c in page.preview_changes()[0]], [run.target])
        page.apply_formula(wait.target, wait.suggestion, True)
        self.assertFalse(wait.checked)
        page.rows[id(run)].setCheckState(0, Qt.Unchecked)
        page.undo_buttons["test-plan"].click()
        self.assertEqual((run.checked, run.text, run.edited), (False, "80", False))
        self.assertEqual(run.ai_value, 85)
        self.assertFalse(page.undo_buttons["test-plan"].isEnabled())

    def test_type_filter_limits_adoption_preview_and_undo_to_visible_items(self):
        page = self.page
        wait, run = self.prepare_adoption()
        page.field_filter.setCurrentText("仅执行时间")
        page.plan_buttons["test-plan"].click()
        self.assertTrue(wait.checked)
        self.assertFalse(wait.edited)
        self.assertEqual([c.target for c in page.preview_changes()[0]], [run.target])
        self.assertEqual(page.preview_changes()[1], 1)
        page.field_filter.setCurrentText("仅等待时间")
        page.plan_buttons["test-plan"].click()
        self.assertEqual((wait.text, run.text), ("35", "85"))
        page.field_filter.setCurrentIndex(0)
        page.undo_buttons["test-plan"].click()
        self.assertEqual((wait.text, run.text), ("30", "85"))
        page.field_filter.setCurrentText("仅执行时间")
        page.clear_checks.click()
        self.assertTrue(wait.checked)
        self.assertFalse(run.checked)
        page.undo_buttons["test-plan"].click()
        self.assertEqual(run.text, "80")
        self.assertFalse(run.checked)
        self.assertEqual(page.preview_changes(), ([], 1))

    def test_selected_ai_and_manual_values_survive_other_field_undo(self):
        page = self.page
        wait, run = self.prepare_adoption()
        page.rows[id(wait)].setSelected(True)
        page.adopt_button.click()
        self.assertEqual((wait.text, run.text), ("35", "80"))
        page.plan_buttons["test-plan"].click()
        page.undo_selected.click()
        self.assertEqual((wait.text, run.text), ("30", "85"))
        page.tree.clearSelection()
        page.rows[id(run)].setSelected(True)
        with patch("app.plan_timeout_page.QInputDialog.getText", return_value=("99", True)):
            page.edit_fields()
        page.adopt_plan("test-plan")
        page.undo_plan("test-plan")
        self.assertEqual((run.text, run.source, run.edited), ("99", "手填", True))
        self.assertIsNone(run.before_adoption)

    def test_undo_survives_draft_reload_and_old_draft_has_safe_reset(self):
        from app.plan_timeout_page import PlanTimeoutPage
        wait, run = self.prepare_adoption()
        self.page.adopt_plan("test-plan")
        with patch("app.plan_timeout_page.save_review") as save:
            self.page.persist_review()
        draft = save.call_args.args[0]
        old = draft["test-plan"]["fields"][0]
        old.pop("before_adoption")
        old["toggled"] = True
        page = PlanTimeoutPage()
        self.addCleanup(page.deleteLater)
        with patch("app.plan_timeout_page.read_review", return_value=draft), \
             patch("app.plan_timeout_page.save_review") as save_again:
            page.activate()
            page.undo_buttons["test-plan"].click()
            current = page.by_target[run.target]
            self.assertEqual((current.text, current.source, current.checked), ("80", "公式", True))
            page.undo_buttons["test-plan"].click()
            prior = page.by_target[wait.target]
            self.assertEqual((prior.text, prior.source, prior.checked, prior.edited), ("30", "公式", False, False))
            page.shutdown()
            save_again.assert_called_once()

    def test_change_invalidates_undo_and_hidden_scope_stays_unsigned(self):
        from PySide6.QtCore import Qt
        page = self.page
        wait, run = self.prepare_adoption()
        page.rows[id(wait)].setCheckState(0, Qt.Unchecked)
        page.adopt_plan("test-plan")
        page.apply_plans({"test-plan":self.enabled}, [])
        self.assertFalse(page.by_target[wait.target].checked)
        self.assertTrue(page.undo_buttons["test-plan"].isEnabled())
        page.apply_plans({"test-plan":{**self.enabled,"updateTime":"changed"}}, [])
        self.assertFalse(page.undo_buttons["test-plan"].isEnabled())
        self.assertFalse(page.by_target[run.target].checked)
        self.assertFalse(page.by_target[run.target].text)

    def test_undo_dialog_selects_just_wait_and_cancel_does_nothing(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication, QPushButton
        page = self.page
        wait, run = self.prepare_adoption()
        changes, _ = page.preview_changes()
        def choose_wait():
            dialog = QApplication.activeModalWidget()
            buttons = {b.text():b for b in dialog.findChildren(QPushButton)}
            if "仅等待" in buttons and "核对并预览" in buttons and not buttons["核对并预览"].isEnabled():
                buttons["仅等待"].click()
                buttons["核对并预览"].click()
            else:
                dialog.reject()
        QTimer.singleShot(0, choose_wait)
        self.assertEqual([c.target for c in page.select_undo_fields(changes)], [wait.target])
        QTimer.singleShot(0, lambda: QApplication.activeModalWidget().reject())
        self.assertEqual(page.select_undo_fields(changes), [])

    def test_defaults_and_filter_keep_checked_but_exclude_hidden_items(self):
        wait = Target("test-plan")
        run = Target("test-plan", "test-app")
        disabled = Target("disabled")
        result = Suggestion(70, self.samples, 30, "", {})
        for target in (wait, run, disabled):
            self.page.apply_formula(target, result, target != disabled)
        self.assertFalse(self.page.by_target[disabled].checked)
        self.page.search.setText("等待")
        changes, excluded = self.page.preview_changes()
        self.assertEqual([row.target for row in changes], [wait])
        self.assertEqual(excluded, 1)
        self.page.search.clear()
        self.assertEqual(len(self.page.preview_changes()[0]), 2)
        self.page.tabs.setCurrentIndex(2)
        self.assertTrue(self.page.preview_button.isHidden())
        self.assertTrue(self.page.manual_button.isHidden())
        self.assertEqual(self.page.preview_changes(), ([], 2))

    def test_late_formula_and_ai_do_not_override_manual_value(self):
        wait = Target("test-plan")
        field = self.page.by_target[wait]
        field.text, field.source, field.edited, field.checked = "无", "手填", True, True
        result = Suggestion(50, self.samples, 30, "", {})
        self.page.apply_formula(wait, result, True)
        self.page.handle("ai", (wait, 80, "AI 原因"))
        self.assertEqual(field.text, "无")
        self.assertEqual(field.ai_value, 80)
        change = self.page.preview_changes()[0][0]
        self.assertFalse(change.after.enabled)
        self.assertEqual(change.source, "手填")

    def test_equal_or_decreasing_formula_is_not_preselected(self):
        field = self.page.by_target[Target("test-plan")]
        for proposed in (10, 5):
            self.page.apply_formula(field.target, Suggestion(proposed, self.samples, 30, "", {}), True)
            self.assertFalse(field.checked)
        field.checked = True
        self.page.apply_formula(field.target, Suggestion(10, self.samples, 30, "", {}), True)
        self.assertEqual(self.page.preview_changes()[0], [])

    def test_stop_preserves_ready_formula_and_marks_pending(self):
        wait, run = Target("test-plan"), Target("test-plan", "test-app")
        self.page.generation_keys = {wait, run}
        self.page.by_target[run].note = "历史样本核对中"
        self.page.apply_formula(wait, Suggestion(45, self.samples, 30, "", {}), True)
        self.page.handle("stopped", ())
        self.assertEqual(self.page.by_target[wait].text, "45")
        self.assertIn("未完成", self.page.by_target[run].note)

    def test_important_controls_have_tooltips(self):
        from PySide6.QtWidgets import QPushButton
        for button in self.page.findChildren(QPushButton):
            self.assertTrue(button.toolTip(), button.text())

    def test_steps_wait_for_samples_and_formula_before_ai(self):
        key = Target("test-plan")
        self.assertFalse(self.page.formula_button.isEnabled())
        self.assertFalse(self.page.ai_button.isEnabled())
        scan = Mock(samples={key: self.samples})
        scan.result.return_value = Suggestion(50, self.samples, 30, "", {})
        self.page.sample_fields = {key: "等待"}
        self.page.handle("scan_created", (scan,))
        self.page.handle("samples_ready", ({key: 30},))
        self.page.update_actions()
        self.assertTrue(self.page.formula_button.isEnabled())
        self.assertFalse(self.page.ai_button.isEnabled())
        with patch("app.plan_timeout_page.analyze_formulas") as ai:
            self.page.formula_button.click()
            ai.assert_not_called()
        self.assertIn("有效 1 项", self.page.formula_label.text())
        self.assertTrue(self.page.ai_button.isEnabled())

    def test_failed_history_step_keeps_formula_and_ai_status(self):
        self.page.active_step = "history"
        before = self.page.ai_label.text()
        self.page.handle("error", (False, "控制台任务历史分页失败", "probe-123"))
        self.assertIn("probe-123", self.page.history_label.text())
        self.assertEqual(self.page.ai_label.text(), before)

    def test_cached_review_can_be_restored_and_is_not_writable_offline(self):
        from app.plan_timeout_page import PlanTimeoutPage
        target = Target("test-plan")
        self.page.apply_formula(target, Suggestion(50, self.samples, 30, "", {}, NOW), True)
        self.page.handle("ai", (target, 55, "测试依据"))
        with patch("app.plan_timeout_page.save_review") as save:
            self.page.persist_review()
        page = PlanTimeoutPage()
        self.addCleanup(page.deleteLater)
        with patch("app.plan_timeout_page.read_review", return_value=save.call_args.args[0]):
            page.activate()
        self.assertEqual(page.by_target[target].ai_value, 55)
        self.assertEqual(len(page.by_target[target].suggestion.samples), 5)
        self.assertFalse(page.preview_button.isEnabled())

    def test_plan_adopt_prefers_ai_and_result_filter_shows_failed_fields(self):
        wait, run = Target("test-plan"), Target("test-plan", "test-app")
        self.page.apply_formula(wait, Suggestion(50, self.samples, 30, "", {}), True)
        self.page.handle("ai", (wait, 70, "测试依据"))
        self.page.apply_formula(run, Suggestion(None, [], 90, "合格样本不足 5 条", {}), True)
        self.page.update_actions()
        self.page.plan_buttons["test-plan"].click()
        self.assertEqual(self.page.by_target[wait].text, "70")
        self.page.result_filter.setCurrentIndex(2)
        self.assertIn(id(self.page.by_target[run]), self.page.rows)
        self.assertNotIn(id(self.page.by_target[wait]), self.page.rows)

    def test_interrupted_scan_cannot_submit_or_adopt_old_suggestions(self):
        key = Target("test-plan")
        field = self.page.by_target[key]
        self.page.apply_formula(key, Suggestion(70, self.samples, 30, "", {}), True)
        field.ai_value = 80
        field.note = "未完成：控制台读取中断 · 显示上次结果"
        self.page.result_filter.setCurrentIndex(3)
        self.assertIn(id(field), self.page.rows)
        self.assertFalse(self.page.plan_picks("test-plan"))
        self.assertFalse(self.page.analyzable_fields())
        self.assertEqual(self.page.preview_changes(), ([], 1))
        field.source = "手填"
        self.assertEqual(len(self.page.preview_changes()[0]), 1)

    def test_continue_via_gui_restart_reuses_local_evidence_and_only_unfinished_ai(self):
        from app.plan_timeout_page import PlanTimeoutPage
        from rpa_monitor import storage, timeout_cache, timeout_suggestions as engine
        from rpa_monitor.ai_backend import AIUnavailable
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for module in (timeout_cache, storage, engine):
            self.enterContext(patch.object(module, "DATA_DIR", Path(temp.name)))
        self.enterContext(patch.object(timeout_cache, "scope", return_value="offline-test"))
        self.enterContext(patch.object(engine, "_local_retry_ids", return_value=set()))
        self.enterContext(patch("rpa_monitor.config.load_settings", return_value={}))
        self.enterContext(patch.object(engine.RequestBudget, "__call__", return_value=None))
        console = self.enterContext(patch("app.plan_timeout_page.ConsoleSession")).return_value
        client = self.enterContext(patch.object(engine, "YingdaoClient")).return_value
        ai = self.enterContext(patch.object(engine, "complete_structured"))
        plan = self.enabled
        now = datetime.now(engine.CST)
        plan["createTime"] = plan["updateTime"] = (now - timedelta(days=99)).isoformat()
        console.iter_plans.return_value = [({"uuid": "test-plan", "name": plan["name"]}, True)]
        console.read.return_value = plan
        with patch("test_timeout_suggestions.NOW", now):
            rows = [evidence(i, days=3) for i in range(8)]
        details = {task["taskUuid"]: detail for task, detail, _ in rows}
        client.list_jobs.return_value = [job for _, _, jobs in rows for job in jobs.values()]
        console.iter_task_history.return_value = [task for task, _, _ in rows]
        console.iter_application_history.return_value = [
            dict(job, sceneInstUuid=task["taskUuid"], jobStatus="finish")
            for task, _, jobs in rows for job in jobs.values()]

        def interrupted(uid):
            if console.read_task_instance.call_count == 4:
                raise engine.ConsoleReadError(503, transient=True)
            return details[uid]

        console.read_task_instance.side_effect = interrupted
        def drain(page):
            deadline = monotonic() + 5
            while page.busy:
                self.app.processEvents()
                page.poll()
                self.assertLess(monotonic(), deadline)
                sleep(.005)
            page.poll()

        def open_page():
            page = PlanTimeoutPage()
            self.addCleanup(page.deleteLater)
            self.addCleanup(page.shutdown)
            page.activate()
            self.assertFalse(page.preview_button.isEnabled())
            page.cache.set("test-synthetic-token", None)
            page.update_actions()
            page.refresh.click()
            drain(page)
            self.assertTrue(page.continue_button.isEnabled(), page.plan_label.text())
            return page

        first = open_page()
        first.continue_button.click()
        drain(first)
        self.assertIn("503", first.history_label.text())
        self.assertEqual(len(first.sample_scan.seen), 3)
        first.shutdown()
        fresh = open_page()
        fresh.continue_button.click()
        drain(fresh)
        self.assertIn("有效 3 项", fresh.formula_label.text(), fresh.history_label.text())
        self.assertEqual(console.read_task_instance.call_count, 9)
        ai.assert_not_called()
        stored = timeout_cache.read_review()["test-plan"]
        self.assertEqual(stored["executeScope"], "any")
        self.assertNotIn("'settings':", str(stored))
        self.assertNotIn("preserve", str(stored))
        self.assertNotIn("test-synthetic-token", str(stored))
        self.assertTrue(all(len(f["suggestion"]["samples"]) == 8 for f in stored["fields"]))
        fresh.shutdown()
        count = client.list_jobs.call_count
        page = open_page()
        success = ({"action": "adopt", "minutes": 0, "reason": "保留公式"}, "")
        review = ({"action": "review", "minutes": 0, "reason": "核实业务高峰"}, "")
        ai.side_effect = [success, AIUnavailable("离线模拟异常"), success, review]
        page.include_ai.setChecked(True)
        page.continue_button.click()
        drain(page)
        self.assertEqual(ai.call_count, 2)
        self.assertIn("还需处理 2 项", page.ai_label.text())
        page.result_filter.setCurrentIndex(4)
        self.assertEqual(len(page.rows), 2)
        page.shutdown()
        final = open_page()
        final.include_ai.setChecked(True)
        final.continue_button.click()
        drain(final)
        self.assertEqual(ai.call_count, 4)
        self.assertIn("完成 3/3 项 · 复用 1 项", final.ai_label.text())
        self.assertEqual(client.list_jobs.call_count, count)
        final.result_filter.setCurrentIndex(5)
        self.assertEqual(len(final.rows), 1)
        self.assertEqual(sum(f["ai_value"] is not None for f in
                             timeout_cache.read_review()["test-plan"]["fields"]), 2)
        console.submit_update.assert_not_called()
        console.save.assert_not_called()


class GenerationTests(unittest.TestCase):
    def test_formula_published_before_ai_failure_and_no_fallback(self):
        from app.plan_timeout_page import generate
        from rpa_monitor.ai_backend import AIUnavailable
        plan = fixture()
        target = Target(plan["scheduleUuid"])
        samples = [Sample(str(i), str(i), NOW, NOW, NOW + timedelta(minutes=10)) for i in range(5)]
        scan = Mock()
        scan.extended_targets = set()
        scan.result.return_value = Suggestion(20, samples, 30, "", {})
        scan.advanced = {}
        emit = Mock()
        with patch("rpa_monitor.timeout_suggestions.HistoryScan", return_value=scan), \
             patch("rpa_monitor.timeout_suggestions.YingdaoClient"), \
             patch("rpa_monitor.config.load_settings", return_value={"ai_backend": "api"}), \
             patch("rpa_monitor.timeout_suggestions.analyze", side_effect=AIUnavailable("模拟后端失败")) as ai:
            generate(Mock(), {target.plan_id: plan}, {target: "等待"}, {}, Event(), emit, auto=True)
        calls = [call.args for call in emit.call_args_list]
        formula_index = next(i for i, args in enumerate(calls) if args[0] == "formula")
        error_index = next(i for i, args in enumerate(calls) if args[-1] == "模拟后端失败")
        self.assertLess(formula_index, error_index)
        self.assertEqual(ai.call_args.kwargs["settings"], {"ai_backend": "api"})

    def test_no_ai_launch_after_stop(self):
        from app.plan_timeout_page import generate
        plan = fixture()
        target = Target(plan["scheduleUuid"])
        scan = Mock()
        scan.extended_targets = set()
        scan.advanced = {}
        scan.result.return_value = Suggestion(20, [], 30, "", {})
        stop = Event()
        with patch("rpa_monitor.timeout_suggestions.HistoryScan", return_value=scan), \
             patch("rpa_monitor.timeout_suggestions.YingdaoClient"), \
             patch("rpa_monitor.config.load_settings", return_value={}), \
             patch("rpa_monitor.timeout_suggestions.analyze") as ai:
            scan.scan.side_effect = lambda *args: stop.set()
            with self.assertRaises(Stopped):
                generate(Mock(), {target.plan_id: plan}, {target: "等待"}, {}, stop, Mock(), auto=True)
        ai.assert_not_called()
