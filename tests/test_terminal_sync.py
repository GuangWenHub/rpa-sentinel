import copy
import tempfile
import unittest
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from rpa_monitor import storage, statistics, terminal_sync, monitor, cli
from rpa_monitor.execution_history import read_history

NOW = datetime(2026, 11, 14, 16, 0, tzinfo=timezone(timedelta(hours=8)))


def job(uid, status="error", day="2026-11-02"):
    return {"jobUuid": uid, "status": status, "taskName": "每日_任务_" + uid,
            "triggerTime": day + " 08:00:00", "robotName": "应用", "robotUuid": "app", "scheduleUuid": "plan" + uid}


class TerminalSyncTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(); self.addCleanup(directory.cleanup)
        for patcher in (patch.object(storage, "DATA_DIR", Path(directory.name)), patch.object(storage, "ensure_layout")):
            patcher.start(); self.addCleanup(patcher.stop)
        self.client = Mock()

    def sync(self, **kwargs): return terminal_sync.sync_terminal_states(self.client, now=NOW, **kwargs)

    def test_checkpoint_permission_error_does_not_hide_saved_recovery(self):
        rows = [job(str(i)) for i in range(61)]
        storage.write_json("run_records.json", [
            *rows, job("handled", day=datetime.now(terminal_sync.BEIJING).date().isoformat())
        ])
        storage.write_ndjson("anomalies.ndjson", [
            {"job": row, "handlingStatus": "pending", "resolved": False, "needsAttention": i < 60}
            for i, row in enumerate(rows)
        ])
        self.client.query_job.side_effect = lambda uid: {"jobUuid": uid, "status": "finish", "triggerTime": None, "taskName": None}

        def write(name, value):
            if name == terminal_sync.STATE_FILE:
                raise PermissionError("file occupied")
            storage.write_json(name, value)

        with patch.object(monitor, "YingdaoClient", return_value=self.client), \
             patch.object(monitor, "load_settings", return_value={"recovery_batch_size": 1}), \
             patch.object(terminal_sync, "write_json", side_effect=write):
            result = monitor.sync_pending()
        self.assertEqual(result["recoverySync"]["resolved"], 61)
        self.assertFalse(result["terminalSync"]["checkpointSaved"])
        self.assertTrue(result["terminalSync"]["diagnosticId"])
        self.assertTrue(all(row["handlingStatus"] == "resolved" for row in storage.read_ndjson("anomalies.ndjson")))
        self.assertTrue(all(row["status"] == "finish" and row["triggerTime"] and row["taskName"]
                            for row in storage.read_json("run_records.json", [])))
        self.assertEqual(self.client.query_job.call_count, 62)
        self.client.retry_job.assert_not_called()

    def test_handled_and_recycled_twelve_state_changes_preserve_evidence_and_both_statistics(self):
        rows = [job(str(i), "error" if i < 3 else "cancel") for i in range(12)]
        originals = [{"job": copy.deepcopy(row), "handlingStatus": "ignored" if i % 2 else "resolved", "resolved": bool(i % 2 == 0)} for i, row in enumerate(rows)]
        storage.write_json("run_records.json", rows)
        storage.write_ndjson("anomalies.ndjson", originals[:6]); storage.write_ndjson("recycle_bin.ndjson", originals[6:])
        storage.write_json("monitor_state.json", {"completedThrough": "keep"})
        before = {name: (storage.DATA_DIR / name).read_bytes() for name in ("anomalies.ndjson", "recycle_bin.ndjson", "monitor_state.json")}
        self.client.query_job.side_effect = lambda uid: {"jobUuid": uid, "status": "cancel" if uid == "2" else "finish", "taskName": None,
                                                       "triggerTime": "2026-11-14 15:00:00", "scheduleUuid": None, "robotUuid": None}
        result = self.sync()
        self.assertEqual((result["queried"], result["changed"], result["queryFailed"]), (12, 12, 0))
        saved = storage.read_json("run_records.json", [])
        for row in saved:
            self.assertEqual(row["triggerTime"], "2026-11-02 08:00:00")
            self.assertEqual(row["scheduleUuid"], "plan" + row["jobUuid"])
            self.assertEqual(row["currentStateEvidence"]["source"], "job/query")
            self.assertFalse(row["isAdvancedTask"])
        for name, raw in before.items(): self.assertEqual((storage.DATA_DIR / name).read_bytes(), raw)
        facts = read_history(); self.assertEqual(len(facts), 3)
        raw = statistics.calculate(saved, {}, {}, "2026-11-01", "2026-11-14", failure_history=facts)
        final = statistics.calculate(saved, {}, {"retry_mode": "final"}, "2026-11-01", "2026-11-14", failure_history=facts)
        self.assertEqual((raw["summary"]["success"], raw["summary"]["failure"], raw["summary"]["denominator"], raw["summary"]["recovered"]), (9, 3, 12, 2))
        self.assertEqual((final["summary"]["success"], final["summary"]["failure"], final["summary"]["other"], final["summary"]["denominator"]), (11, 0, 1, 11))
        self.assertEqual(final["summary"]["historicalFailure"], 3)
        self.assertEqual(raw["daily"]["2026-11-02"]["failure"], 3)
        self.assertEqual(sum(x["failure"] for x in raw["trends"]["day"]), 3)
        self.assertEqual(self.sync()["queried"], 0)

    def test_batch_bound_fair_rotation_cooldown_and_restart(self):
        storage.write_json("run_records.json", [job(str(i)) for i in range(5)])
        self.client.query_job.side_effect = lambda uid: {"jobUuid": uid, "status": "error"}
        with patch.object(terminal_sync, "BATCH_SIZE", 2):
            self.assertEqual(self.sync()["queried"], 2)
            self.assertEqual(self.sync()["queried"], 2)
            self.assertEqual(self.sync()["queried"], 1)
            with patch.object(terminal_sync, "write_json") as write:
                self.assertEqual(self.sync()["queried"], 0)
                write.assert_not_called()
        self.assertEqual({call.args[0] for call in self.client.query_job.call_args_list}, {str(i) for i in range(5)})
        self.assertEqual(len(storage.read_json(terminal_sync.STATE_FILE, {})["checks"]), 5)
        self.assertEqual(terminal_sync.sync_terminal_states(self.client, now=NOW + timedelta(hours=6))["queried"], 5)

    def test_failure_wrong_id_unknown_state_backoff_and_valid_retry(self):
        for invalid in (RuntimeError("private message"), {}, {"jobUuid": "wrong", "status": "finish"}, {"jobUuid": "a", "status": "new-unknown"}):
            with self.subTest(invalid=type(invalid).__name__):
                storage.write_json(terminal_sync.STATE_FILE, {})
                storage.write_json("run_records.json", [job("a")])
                self.client.query_job.side_effect = invalid if isinstance(invalid, Exception) else None
                self.client.query_job.return_value = invalid
                self.assertEqual(self.sync()["queryFailed"], 1)
                self.assertEqual(storage.read_json("run_records.json", [])[0]["status"], "error")
                self.assertEqual(self.sync()["queried"], 0)
                self.client.query_job.side_effect = None
                self.client.query_job.return_value = {"jobUuid": "a", "status": "finish"}
                self.assertEqual(terminal_sync.sync_terminal_states(self.client, now=NOW + timedelta(minutes=10))["changed"], 1)
                self.assertNotIn("private message", (storage.DATA_DIR / terminal_sync.STATE_FILE).read_text(encoding="utf-8"))

    def test_concurrent_newer_observation_is_not_overwritten(self):
        storage.write_json("run_records.json", [job("a")])
        def query(uid):
            storage.write_json("run_records.json", [job("a", "finish")])
            return {"jobUuid": uid, "status": "error"}
        self.client.query_job.side_effect = query
        result = self.sync()
        self.assertEqual(result["conflicts"], 1)
        self.assertEqual(result["updated"], 0)
        self.assertEqual(storage.read_json("run_records.json", [])[0]["status"], "finish")

    def test_horizon_explicit_history_window_and_fresh_query_reuse(self):
        storage.write_json("run_records.json", [job("old", day="2026-09-01"), job("fresh")])
        self.assertEqual(self.sync(skip_ids={"fresh"})["queried"], 0)
        self.client.query_job.side_effect = lambda uid: {"jobUuid": uid, "status": "finish"}
        result = self.sync(start="2026-09-01", end="2026-09-30")
        self.assertEqual(result["queried"], 1)
        self.client.query_job.assert_called_once_with("old")

    def test_time_budget_leaves_remaining_jobs_for_later(self):
        storage.write_json("run_records.json", [job("a"), job("b")])
        self.client.query_job.side_effect = lambda uid: {"jobUuid": uid, "status": "finish"}
        with patch.object(terminal_sync, "time", Mock(monotonic=Mock(side_effect=[0, 0, 21]))):
            result = self.sync()
        self.assertEqual(result["queried"], 1); self.assertEqual(result["deferred"], 1)

    def test_save_failure_does_not_advance_recheck_progress(self):
        storage.write_json("run_records.json", [job("a")])
        self.client.query_job.return_value = {"jobUuid": "a", "status": "finish"}
        real_write = terminal_sync.write_json
        def fail(name, value):
            if name == "run_records.json": raise OSError("disk failure")
            real_write(name, value)
        with patch.object(terminal_sync, "write_json", side_effect=fail):
            with self.assertRaises(OSError): self.sync()
        self.assertFalse(storage.read_json(terminal_sync.STATE_FILE, {}))
        self.assertEqual(storage.read_json("run_records.json", [])[0]["status"], "error")

    def test_operation_lease_prevents_overlapping_batches(self):
        storage.write_json("run_records.json", [job("a")])
        with storage.operation_lock("execution_sync") as acquired:
            self.assertTrue(acquired); results = []
            worker = threading.Thread(target=lambda: results.append(self.sync()))
            worker.start(); worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertEqual(results[0]["skipped"], "busy")
            # Same-thread nested use by run_scan is permitted.
            with storage.operation_lock("execution_sync") as nested: self.assertTrue(nested)
        self.client.query_job.assert_not_called()

    def test_nonterminal_response_returns_to_active_tracking(self):
        storage.write_json("run_records.json", [job("a", "cancel")])
        self.client.query_job.return_value = {"jobUuid": "a", "status": "running"}
        self.sync()
        row = storage.read_json("run_records.json", [])[0]
        self.assertTrue(row["executionTracking"]["pending"])
        self.assertEqual(row["status"], "running")

    def test_newly_discovered_error_retains_original_identity_and_is_not_an_advanced_task(self):
        original = job("a", "cancel")
        storage.write_json("run_records.json", [original])
        self.client.query_job.return_value = {"jobUuid": "a", "status": "error", "taskName": None, "triggerTime": None, "robotName": "应用"}
        self.sync()
        row = storage.read_json("run_records.json", [])[0]
        self.assertEqual(row["firstFailure"]["job"]["taskName"], original["taskName"])
        self.assertEqual(row["firstFailure"]["job"]["triggerTime"], original["triggerTime"])
        self.assertEqual(row["firstFailure"]["source"], "job/query")
        self.assertEqual(row["currentStateEvidence"]["previousStatus"], "cancel")
        result = statistics.calculate([row], {}, {"exclude_advanced": True}, "2026-11-01", "2026-11-14", failure_history=read_history())
        self.assertEqual(result["summary"]["failure"], 1)

    def test_real_advanced_task_missing_trigger_in_failure_can_backfill_date_without_inclusion(self):
        row = job("advanced", "error"); row["taskName"] = None
        incomplete = {"job": {"jobUuid": "advanced", "status": "error", "robotName": "应用", "startTime": "2026-11-02 16:57:19"}, "source": "run_records", "observedAt": ""}
        storage.write_json("execution_history.json", {"version": 1, "failures": {"advanced": incomplete}})
        row["firstFailure"] = incomplete
        storage.write_json("run_records.json", [row])
        fact = read_history()["advanced"]
        self.assertEqual(fact["job"]["triggerTime"], row["triggerTime"])
        self.assertFalse(fact["job"].get("taskName"))
        result = statistics.calculate([row], {}, {"exclude_advanced": True}, "2026-11-01", "2026-11-14", failure_history=read_history())
        self.assertEqual(result["summary"]["total"], 0)
        self.assertEqual(result["excludedAdvanced"], 1)

    def test_scan_and_manual_sync_refresh_ignored_terminated_records_without_ai_or_retry(self):
        original = job("a", day=datetime.now(terminal_sync.BEIJING).date().isoformat())
        storage.write_json("run_records.json", [original])
        storage.write_ndjson("anomalies.ndjson", [{"job": original, "needsAttention": True, "handlingStatus": "ignored", "resolved": False}])
        self.client.list_jobs.return_value = []
        self.client.query_job.return_value = {"jobUuid": "a", "status": "finish"}
        with patch.object(monitor, "YingdaoClient", return_value=self.client), patch.object(monitor, "load_settings", return_value={}), patch.object(monitor, "housekeeping"), patch.object(monitor, "analyze") as ai:
            result = monitor.run_scan(force=True, analyze_ai=False)
        self.assertEqual(result["terminalSync"]["changed"], 1)
        self.assertEqual(storage.read_ndjson("anomalies.ndjson")[0]["handlingStatus"], "ignored")
        self.client.retry_job.assert_not_called(); ai.assert_not_called()

    def test_terminal_sync_cli_dispatches_separately_from_scan(self):
        with patch.object(cli, "sync_terminal_states", return_value={"ok": True}) as sync, patch.object(cli, "_print"):
            self.assertEqual(cli.main(["terminal-sync", "--start", "2026-11-01", "--end", "2026-11-14"]), 0)
            sync.assert_called_once_with(start="2026-11-01", end="2026-11-14")


if __name__ == "__main__": unittest.main()
