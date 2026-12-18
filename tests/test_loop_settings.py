import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rpa_monitor import codex_ai, config, loop_handling, storage, monitor
from rpa_monitor.loop_handling import ignore_loop_anomalies
from rpa_monitor.rules import annotate_attention, retry_guards


class LoopSettingsTests(unittest.TestCase):
    def test_default_bounds_and_roundtrip(self):
        for value, expected in ((None, 5), (True, 5), ("bad", 5), (0, 1), (2000, 1000), ("9", 9)):
            self.assertEqual(config.loop_error_threshold(value), expected)
        with tempfile.TemporaryDirectory() as folder, patch.object(config, "SETTINGS_FILE", Path(folder) / "settings.json"), patch.object(config, "ensure_layout"):
            self.assertEqual(config.load_settings()["loop_error_threshold"], 5)
            config.save_settings({"loop_error_threshold": 9})
            self.assertEqual(config.load_settings()["loop_error_threshold"], 9)

    def test_custom_names_persist_and_can_be_removed(self):
        name = "每日0-8点-2h/次_示例_测试组_申请确认"
        with tempfile.TemporaryDirectory() as folder, patch.object(config, "SETTINGS_FILE", Path(folder) / "settings.json"), patch.object(config, "ensure_layout"):
            self.assertEqual(config.load_settings()["loop_task_names"], [])
            config.save_settings({"loop_task_names": [f" {name} ", "", name, 2]})
            self.assertEqual(config.load_settings()["loop_task_names"], [name])
            config.save_settings({"loop_error_threshold": 9})
            self.assertEqual(config.load_settings()["loop_task_names"], [name])
            config.save_settings({"loop_task_names": []})
            self.assertEqual(config.load_settings()["loop_task_names"], [])

    def test_custom_name_requires_full_match_and_blocks_ai_and_auto_retry(self):
        name = "每日0-8点-2h/次_示例_测试组_申请确认"
        registered = {"taskName": name, "robotUuid": "app", "status": "error"}
        similar = {**registered, "taskName": name + "_补跑"}
        configured = {"loop_task_names": [name]}
        annotate_attention([registered, similar], 5, [name])
        self.assertTrue(registered["isLoopTask"])
        self.assertFalse(registered["needsAttention"])
        self.assertFalse(similar["isLoopTask"])
        self.assertTrue(similar["needsAttention"])
        self.assertIn("循环任务禁止自动重试", retry_guards(registered, configured, [], {}, 0))
        with patch.object(codex_ai, "load_settings", return_value=configured), patch.object(codex_ai, "complete_structured") as complete:
            with self.assertRaisesRegex(ValueError, "循环任务"):
                codex_ai.analyze(registered)
            complete.assert_not_called()

    def test_custom_threshold_and_success_reset_keep_ai_disabled(self):
        rows = [{"jobUuid": str(i), "taskName": "10min_demo", "robotUuid": "app", "status": status, "triggerTime": str(i)}
                for i, status in enumerate(["error"] * 3 + ["finish"] + ["error"] * 3)]
        self.assertEqual([r["needsAttention"] for r in annotate_attention(rows, 3)], [False, False, True, False, False, False, True])
        self.assertFalse(any(r["aiEligible"] for r in rows))
        self.assertFalse(any(r["needsAttention"] for r in annotate_attention(rows, 10)))
        rows.append({"taskName": "daily", "robotUuid": "other", "status": "error", "triggerTime": "9"})
        self.assertTrue(annotate_attention(rows, 10)[-1]["needsAttention"])

    def test_raising_threshold_preserves_handled_attention_history(self):
        job = {"jobUuid": "one", "taskName": "10min_demo", "status": "error", "needsAttention": False, "isLoopTask": True}
        for handling in ("resolved", "ignored"):
            previous = [{"job": copy.deepcopy(job), "handlingStatus": handling, "resolved": handling == "resolved", "needsAttention": True}]
            saved = monitor._upsert_anomalies([job], previous)[0]
            self.assertTrue(saved["needsAttention"])
            self.assertEqual(saved["handlingStatus"], handling)


class LoopBatchTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        for p in (patch.object(storage, "DATA_DIR", Path(self.folder.name)), patch.object(storage, "ensure_layout"),
                  patch.object(loop_handling, "load_settings", return_value={"loop_task_names": []})):
            p.start()
            self.addCleanup(p.stop)
        self.rows = [{"job": {"jobUuid": str(i), "taskName": name, "status": "error"}, "handlingStatus": handling,
                      "resolved": resolved, "needsAttention": False, "isLoopTask": False}
                     for i, (name, handling, resolved) in enumerate([
                         ("10min_a", "pending", False), ("20min_b", "", False), ("daily", "pending", False),
                         ("10min_done", "resolved", True), ("10min_ignored", "ignored", False),
                         ("10min_old", None, False), ("10min_recycled", "pending", False)])]
        self.rows[5]["job"]["triggerTime"] = "2026-10-01 08:00:00"
        storage.write_ndjson("anomalies.ndjson", self.rows)
        storage.write_ndjson("recycle_bin.ndjson", [{"job": {"jobUuid": "6"}}])

    def test_preview_no_write_then_atomic_apply_all_pending_loops(self):
        preview = ignore_loop_anomalies()
        self.assertEqual(preview["count"], 3)
        self.assertEqual(storage.read_ndjson("anomalies.ndjson"), self.rows)
        self.assertEqual(ignore_loop_anomalies(preview["revision"])["changed"], 3)
        after = storage.read_ndjson("anomalies.ndjson")
        for i in (0, 1, 5):
            self.assertEqual(after[i]["handlingStatus"], "ignored")
            self.assertFalse(after[i]["resolved"])
            self.assertIn("handlingUpdatedAt", after[i])
        for i in (2, 3, 4, 6):
            self.assertEqual(after[i], self.rows[i])

    def test_custom_name_in_batch_preview_and_removal_invalidates_preview(self):
        with patch.object(loop_handling, "load_settings", return_value={"loop_task_names": ["daily"]}):
            preview = ignore_loop_anomalies()
        self.assertEqual(preview["count"], 4)
        with self.assertRaisesRegex(RuntimeError, "记录已变化"):
            ignore_loop_anomalies(preview["revision"])
        self.assertEqual(storage.read_ndjson("anomalies.ndjson"), self.rows)

    def test_concurrent_update_aborts_entire_batch(self):
        preview = ignore_loop_anomalies()
        changed = copy.deepcopy(self.rows)
        changed[0].update({"handlingStatus": "resolved", "resolved": True, "handlingUpdatedAt": "new"})
        storage.write_ndjson("anomalies.ndjson", changed)
        with self.assertRaisesRegex(RuntimeError, "记录已变化"):
            ignore_loop_anomalies(preview["revision"])
        self.assertEqual(storage.read_ndjson("anomalies.ndjson"), changed)
