import copy
import json
import subprocess
import sys
import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from rpa_monitor import monitor, recovery, storage, cli, yingdao
from rpa_monitor.rules import apply_handling_status


def anomaly(uid="day-10", handling="pending"):
    return {"job": {"jobUuid": uid, "taskName": "daily-task", "robotUuid": "app",
                    "triggerTime": "2026-10-10 10:00:00", "status": "error", "remark": "original error"},
            "handlingStatus": handling, "resolved": handling == "resolved", "needsAttention": True,
            "analysis": {"summary": "original analysis"}}


def job(uid, status="finish"):
    return {"jobUuid": uid, "status": status, "taskName": "daily-task", "robotUuid": "app",
            "triggerTime": "2026-10-10 10:00:00", "endTime": "2026-10-10 11:28:42"}


class RecoveryTests(unittest.TestCase):
    def test_same_id_success_only_resolves_that_day_and_preserves_evidence(self):
        rows = [anomaly("day-8"), anomaly("day-9"), anomaly("day-10")]
        original = copy.deepcopy(rows[1])
        client = Mock()
        client.query_job.side_effect = lambda uid: job(uid, "error")
        _, stats = recovery.reconcile_pending(rows, [job("day-9")], {}, client)
        self.assertEqual([r["resolved"] for r in rows], [False, True, False])
        self.assertEqual(rows[1]["job"], original["job"])
        self.assertEqual(rows[1]["analysis"], original["analysis"])
        self.assertEqual(rows[1]["resolution"]["successJobUuid"], "day-9")
        self.assertEqual(stats["resolved"], 1)
        self.assertEqual(client.query_job.call_count, 2)

    def test_same_name_success_cannot_resolve_unrelated_id(self):
        rows = [anomaly()]
        client = Mock()
        client.query_job.return_value = job("day-10", "error")
        recovery.reconcile_pending(rows, [job("another-day")], {}, client)
        self.assertFalse(rows[0]["resolved"])

    def test_latest_retry_wins_over_earlier_success(self):
        chains = {"day-10": {"current_job_uuid": "retry-2", "history": [
            {"job_uuid": "day-10", "new_job_uuid": "retry-1"},
            {"job_uuid": "retry-1", "new_job_uuid": "retry-2"}]}}
        for status, expected in [("error", False), ("running", False), ("finish", True)]:
            rows = [anomaly()]
            client = Mock()
            client.query_job.return_value = job("retry-2", status)
            recovery.reconcile_pending(rows, [job("day-10"), job("retry-1")], chains, client)
            self.assertEqual(rows[0]["resolved"], expected)
            client.query_job.assert_called_once_with("retry-2")

    def test_failed_stopped_waiting_and_unknown_never_resolve(self):
        for status in ["running", "waiting", "stop", "error", "unknown"]:
            rows = [anomaly()]
            recovery.reconcile_pending(rows, [job("day-10", status)], {}, Mock())
            self.assertFalse(rows[0]["resolved"])

    def test_query_failure_or_wrong_id_does_not_resolve(self):
        for result in [RuntimeError("offline"), {}, job("wrong-id")]:
            rows = [anomaly()]
            client = Mock()
            if isinstance(result, Exception):
                client.query_job.side_effect = result
            else:
                client.query_job.return_value = result
            _, stats = recovery.reconcile_pending(rows, [], {}, client)
            self.assertFalse(rows[0]["resolved"])
            self.assertEqual(stats["queryFailed"], 1)

    def test_handled_records_are_not_queried(self):
        client = Mock()
        recovery.reconcile_pending([anomaly(handling="resolved"), anomaly(handling="ignored")], [], {}, client)
        client.query_job.assert_not_called()

    def test_query_limit_rotates_even_when_api_fails(self):
        rows = [anomaly(str(i)) for i in range(3)]
        client = Mock()
        client.query_job.side_effect = RuntimeError("offline")
        with patch.object(recovery, "QUERY_LIMIT", 1):
            for _ in range(3):
                recovery.reconcile_pending(rows, [], {}, client)
        self.assertEqual({call.args[0] for call in client.query_job.call_args_list}, {"0", "1", "2"})

    def test_budget_defers_remaining_queries(self):
        client = Mock()
        with patch.object(recovery.time, "monotonic", side_effect=[0, 61]):
            _, stats = recovery.reconcile_pending([anomaly()], [], {}, client)
        self.assertEqual(stats["deferred"], 1)
        client.query_job.assert_not_called()

    def test_concurrent_handling_and_recycle_are_preserved(self):
        snapshot = [anomaly("a"), anomaly("b"), anomaly("c")]
        scanned = copy.deepcopy(snapshot)
        recovery.reconcile_pending(scanned, [job("a"), job("b"), job("c")], {}, Mock())
        current = copy.deepcopy(snapshot[:2])
        apply_handling_status(current, "a", "ignored")
        apply_handling_status(current, "b", "resolved")
        apply_handling_status(current, "b", "pending")
        merged = recovery.merge_scan_anomalies(scanned, snapshot, current, {"c"})
        self.assertEqual({r["job"]["jobUuid"]: r["handlingStatus"] for r in merged}, {"a": "ignored", "b": "pending"})
        self.assertTrue(all("resolution" not in r for r in merged))

    def test_conflicting_retry_chains_do_not_guess(self):
        chains = {"a": {"history": [{"job_uuid": "day-10", "new_job_uuid": "x"}]},
                  "b": {"history": [{"job_uuid": "day-10", "new_job_uuid": "y"}]}}
        rows = [anomaly()]
        client = Mock()
        recovery.reconcile_pending(rows, [], chains, client)
        client.query_job.assert_not_called()
        self.assertFalse(rows[0]["resolved"])


class ScanIntegrationTests(unittest.TestCase):
    def test_scan_queries_missing_pending_job_before_ai_and_persists_resolution(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(storage, "DATA_DIR", Path(directory)), patch.object(storage, "ensure_layout"), patch.object(monitor, "housekeeping"), patch.object(monitor, "load_settings", return_value={}), patch.object(monitor, "YingdaoClient") as factory, patch.object(monitor, "analyze") as ai:
            storage.write_ndjson("anomalies.ndjson", [anomaly()])
            storage.write_json("run_records.json", [job("day-10", "error")])
            client = factory.return_value
            client.list_jobs.return_value = []
            client.query_job.return_value = job("day-10")
            result = monitor.run_scan(force=True)
            saved = storage.read_ndjson("anomalies.ndjson")[0]
            self.assertTrue(saved["resolved"])
            self.assertEqual(saved["job"]["status"], "error")
            self.assertEqual(storage.read_json("run_records.json", [])[0]["status"], "finish")
            self.assertEqual(result["recoverySync"]["resolved"], 1)
            ai.assert_not_called()
            client.retry_job.assert_not_called()

    def test_scan_does_not_resurrect_recycled_anomaly(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(storage, "DATA_DIR", Path(directory)), patch.object(storage, "ensure_layout"), patch.object(monitor, "housekeeping"), patch.object(monitor, "load_settings", return_value={}), patch.object(monitor, "YingdaoClient") as factory:
            storage.write_ndjson("recycle_bin.ndjson", [anomaly()])
            factory.return_value.list_jobs.return_value = [job("day-10", "error")]
            monitor.run_scan(force=True, analyze_ai=False)
            self.assertEqual(storage.read_ndjson("anomalies.ndjson"), [])

    def test_file_lock_serializes_a_second_process(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(storage, "DATA_DIR", Path(directory)), patch.object(storage, "ensure_layout"):
            script = "import sys\nfrom pathlib import Path\nfrom rpa_monitor import storage\nstorage.DATA_DIR=Path(sys.argv[1])\nstorage.ensure_layout=lambda:None\nprint('ready',flush=True)\nwith storage.anomaly_transaction():\n    storage.write_json('child.json', {'ok': True})\nprint('saved',flush=True)\n"
            with storage.anomaly_transaction():
                child = subprocess.Popen([sys.executable, "-X", "utf8", "-c", script, directory],
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                try:
                    self.assertEqual(child.stdout.readline().strip(), "ready")
                    time.sleep(0.1)
                    self.assertIsNone(child.poll())
                    self.assertFalse((Path(directory) / "child.json").exists())
                except BaseException:
                    child.kill()
                    child.communicate()
                    raise
            stdout, stderr = child.communicate(timeout=5)
            self.assertEqual(child.returncode, 0, stderr)
            self.assertIn("saved", stdout)
            self.assertEqual(storage.read_json("child.json", {}), {"ok": True})

    def test_cli_handling_transaction_records_revision(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(storage, "DATA_DIR", Path(directory)), patch.object(storage, "ensure_layout"), patch.object(cli, "_print"):
            storage.write_ndjson("anomalies.ndjson", [anomaly()])
            self.assertEqual(cli.main(["handle", "--job", "day-10", "--value", "resolved"]), 0)
            self.assertIn("handlingUpdatedAt", storage.read_ndjson("anomalies.ndjson")[0])
            with storage.anomaly_transaction():
                with storage.anomaly_transaction():
                    self.assertTrue(storage.read_ndjson("anomalies.ndjson")[0]["resolved"])


class ApiValidationTests(unittest.TestCase):
    def test_http_business_code_success_and_data_must_all_be_valid(self):
        client = yingdao.YingdaoClient.__new__(yingdao.YingdaoClient)
        client.base = "https://example.invalid"
        client._token = "test-only"
        for http, payload, valid in [
            (200, {"success": True, "code": 200, "data": {"jobUuid": "a"}}, True),
            (503, {"success": True, "code": 200, "data": {}}, False),
            (200, {"success": False, "code": 200, "data": {}}, False),
            (200, {"success": True, "code": 500, "data": {}}, False),
            (200, {"success": True, "code": 200}, False),
            (200, {"success": True, "code": 200, "data": None}, False),
        ]:
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.getcode.return_value = http
            response.read.return_value = json.dumps(payload).encode("utf-8")
            with patch.object(yingdao, "urlopen", return_value=response):
                if valid:
                    self.assertEqual(client._post("/query", {})["data"]["jobUuid"], "a")
                else:
                    with self.assertRaises(RuntimeError):
                        client._post("/query", {})


if __name__ == "__main__":
    unittest.main()
