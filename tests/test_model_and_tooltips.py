import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QAbstractButton, QLineEdit, QComboBox, QSpinBox, QTextEdit, QMessageBox
from app.qt_console import MainWindow, RecycleDialog
from rpa_monitor import config, storage, codex_ai


class ModelConfigTests(unittest.TestCase):
    def test_cache_preserves_current_model_and_hides_internal_models(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"CODEX_HOME": folder}):
            Path(folder, "models_cache.json").write_text(json.dumps({"models": [
                {"slug": "visible", "visibility": "list"}, {"slug": "internal", "visibility": "hide"},
                {"slug": "visible", "visibility": "list"}]}))
            self.assertEqual(config.codex_models("custom"), ["custom", "visible"])
            Path(folder, "models_cache.json").write_text("invalid")
            self.assertEqual(config.codex_models("custom"), ["custom"])

    def test_model_save_preserves_session_and_other_env_settings(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(config, "ENV_FILE", Path(folder) / ".env"), patch.object(config, "SETTINGS_FILE", Path(folder) / "settings.json"), patch.object(storage, "DATA_DIR", Path(folder)), patch.object(config, "ensure_layout"), patch.object(storage, "ensure_layout"):
            config.ENV_FILE.write_text("# preserve\nCODEX_SESSION_ID=test-session\nCODEX_MODEL = old\nOTHER=test-only\n")
            config.save_settings({"codex_model": "chosen-model", "frequency_minutes": 15})
            self.assertEqual(config.env("CODEX_MODEL"), "chosen-model")
            self.assertEqual(config.env("CODEX_SESSION_ID"), "test-session")
            self.assertEqual(config.env("OTHER"), "test-only")
            self.assertIn("# preserve", config.ENV_FILE.read_text(encoding="utf-8-sig"))
            self.assertNotIn("codex_model", json.loads(config.SETTINGS_FILE.read_text(encoding="utf-8")))
            self.assertEqual(config.load_settings()["codex_model"], "chosen-model")
            before = config.ENV_FILE.read_text(encoding="utf-8-sig")
            with self.assertRaises(ValueError): config.save_settings({"codex_model": "bad\nCODEX_SESSION_ID=changed"})
            self.assertEqual(config.ENV_FILE.read_text(encoding="utf-8-sig"), before)

    def test_saved_model_is_passed_to_resume_without_new_session(self):
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(config, "ENV_FILE", Path(folder) / ".env"), \
             patch.object(config, "SETTINGS_FILE", Path(folder) / "settings.json"), \
             patch.object(config, "ensure_layout"):
            config.ENV_FILE.write_text("CODEX_MODEL=chosen-model\nCODEX_SESSION_ID=test-session\nCODEX_CLI_PATH=mock-codex\n")
            analysis = {"summary": "test", "likely_causes": [], "suggestions": [], "evidence_sufficient": False, "allow_retry": False, "retry_reason": "test", "risk": "high"}
            def fake_run(command, **kwargs):
                Path(command[command.index("-o") + 1]).write_text(json.dumps(analysis))
                return subprocess.CompletedProcess(command, 0, "", "")
            with patch.object(codex_ai.subprocess, "run", side_effect=fake_run) as run:
                result = codex_ai.analyze({"taskName": "daily", "status": "error"})
            command = run.call_args.args[0]
            self.assertEqual(command[command.index("-m") + 1], "chosen-model")
            self.assertIn("test-session", command)
            self.assertEqual(command[1:3], ["exec", "resume"])
            self.assertEqual(result["model"], "chosen-model")

    def test_timeout_cli_runs_in_isolation_and_does_not_resume(self):
        def fake_run(command, **kwargs):
            Path(command[command.index("-o") + 1]).write_text('{"action":"review"}')
            return subprocess.CompletedProcess(command, 0, "", "")
        with patch.object(codex_ai, "env", side_effect=lambda key, default="": default), \
             patch.object(codex_ai.subprocess, "run", side_effect=fake_run) as run:
            result, _ = codex_ai.run_structured("test", Path("schema.json"), tools_disabled=True)
        command = run.call_args.args[0]
        self.assertEqual(result["action"], "review")
        self.assertNotIn("resume", command)
        self.assertIn("--ephemeral", command)
        self.assertIn("--ignore-user-config", command)
        self.assertIn("shell_tool", command)
        self.assertIn("apps", command)
        self.assertNotEqual(Path(run.call_args.kwargs["cwd"]), codex_ai.PROJECT_DIR)


class TooltipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.commands = []
        for patcher in (patch.object(MainWindow, "_build_tray"), patch.object(MainWindow, "run_cli", autospec=True, side_effect=lambda w,args,success,label,on_error=None:self.commands.append(args))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.window = MainWindow()
        self.window.scheduler.stop()
        self.addCleanup(self.dispose)

    def dispose(self):
        self.window.exit_requested = True
        self.window.details_timer.stop()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_all_buttons_and_input_controls_have_explanatory_tooltips(self):
        self.window.records_loaded([{"job": {"jobUuid": "one", "taskName": "one"}, "needsAttention": True}])
        self.window.search.setText("one")
        for cls in (QAbstractButton, QLineEdit, QComboBox, QSpinBox, QTextEdit):
            for widget in self.window.findChildren(cls):
                self.assertTrue(widget.toolTip(), f"Missing tooltip: {cls.__name__} {widget.objectName()}")
        dialog = RecycleDialog([], self.window)
        for button in dialog.findChildren(QAbstractButton): self.assertTrue(button.toolTip())
        dialog.close()
        box = QMessageBox(QMessageBox.Warning, "test operation", "test", QMessageBox.Yes | QMessageBox.No, self.window)
        box.show()
        self.app.processEvents()
        for button in box.buttons(): self.assertTrue(button.toolTip())
        box.close()

    def test_model_choice_is_loaded_and_included_when_saving(self):
        self.window.settings_loaded({"codex_model": "custom-model", "codex_models": ["custom-model", "other-model"]})
        self.assertEqual(self.window.codex_model.currentText(), "custom-model")
        self.window.codex_model.setCurrentText("other-model")
        self.commands.clear()
        self.window.save_settings()
        self.assertEqual(json.loads(self.commands[0][1])["codex_model"], "other-model")
