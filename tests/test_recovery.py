import copy
import json
from io import StringIO
import subprocess
import sys
import time
import tempfile
import unittest
from pathlib import Path
from datetime import datetime
from unittest.mock import Mock, patch

from rpa_monitor import console_recovery, monitor, recovery, storage, cli, yingdao
from rpa_monitor.plan_timeout import LoginExpired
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
    def test_console_retry_list_uses_latest_exact_child_and_preserves_original(self):
        row = anomaly("old")
        console = Mock()
        console.iter_application_history.return_value = [
            {"jobUuid": "old", "sceneInstUuid": "original", "robotClientUuid": "machine"}]
        console.iter_instance_jobs.return_value = [{"jobUuid": "old", "retryList": [
            {"jobUuid": "retry-new", "startTime": "2026-10-10 11:20:00"},
            {"jobUuid": "retry-old", "startTime": "2026-10-10 11:10:00"}]}]
        client = Mock()
        client.query_job.return_value = job("retry-new")
        _, stats = recovery.reconcile_console_retries([row], {}, console_recovery.ConsoleRetryLookup(console), client)
        client.query_job.assert_called_once_with("retry-new")
        self.assertEqual(stats["resolved"], 1)
        self.assertEqual(row["resolution"]["association"], "console_retry")
        self.assertEqual(row["resolution"]["retryEvidence"]["originalInstanceUuid"], "original")
        self.assertEqual(row["job"]["status"], "error")
        self.assertEqual(row["analysis"], {"summary": "original analysis"})

    def test_console_preserves_inline_failure_from_uncached_retry_list(self):
        row, console, client = anomaly("old"), Mock(), Mock()
        console.iter_application_history.return_value = [
            {"jobUuid": "old", "sceneInstUuid": "original", "robotClientUuid": "machine"}]
        console.iter_instance_jobs.return_value = [{"jobUuid": "old", "retryList": [
            {"jobUuid": "early", "startTime": "2026-10-10 11:10:00", "robotUuid": "app",
             "jobStatus": "error", "jobRemark": "导出异常 token=private", "screenshotUrl": "private"},
            {"jobUuid": "final", "startTime": "2026-10-10 11:20:00"}]}]
        client.query_job.return_value = job("final")
        recovery.reconcile_console_retries([row], {}, console_recovery.ConsoleRetryLookup(console), client)
        client.query_job.assert_called_once_with("final")
        self.assertEqual(row["consoleRetries"]["early"][0]["summary"], "导出异常 …")
        self.assertNotIn("private", str(row))
        self.assertTrue(row["resolved"])

    def test_console_time_ambiguity_preserves_only_verified_app_links(self):
        row, console, client = anomaly("old"), Mock(), Mock()
        console.iter_application_history.return_value = [
            {"jobUuid": "old", "sceneInstUuid": "original", "robotClientUuid": "machine"}]
        console.iter_instance_jobs.return_value = [{"jobUuid": "old", "retryList": [
            {"jobUuid": "a"}, {"jobUuid": "b"}, {"jobUuid": "c"}, {"jobUuid": "missing"}]}]
        lookup = console_recovery.ConsoleRetryLookup(console, [job("a"), job("b"), {**job("c"), "robotUuid": "other"}],
            now=datetime(2026, 12, 20, tzinfo=console_recovery.BEIJING))
        recovery.reconcile_console_retries([row], {}, lookup, client)
        self.assertEqual(row["consoleRetries"], {"a": [], "b": []})
        self.assertFalse(row["resolved"])
        client.query_job.assert_not_called()

    def test_followed_instance_requires_platform_link_and_unique_matching_apps(self):
        def app(uid, instance):
            return {"jobUuid": uid, "sceneInstUuid": instance, "robotUuid": "app"}
        old = {"taskUuid": "original", "sourceUuid": "plan", "createTime": "2026-10-10 10:00:00"}
        child = {"taskUuid": "new", "sourceUuid": "plan", "createTime": "2026-10-10 11:28:00"}
        now = datetime(2026, 10, 10, 15, tzinfo=console_recovery.BEIJING)
        for link, extra, expected in ((False, [], 0), (True, [app("ambiguous", "new")], 0), (True, [], 1)):
            with self.subTest(link=link, extra=extra):
                console, client = Mock(), Mock()
                console.iter_application_history.return_value = [app("old", "original"), app("retry", "new"), *extra]
                console.iter_task_history.side_effect = [[old], [{**child, **(
                    {"followSceneInstUuid": "original"} if link else {})}]]
                client.query_job.return_value = job("retry")
                row = anomaly("old")
                _, stats = recovery.reconcile_console_retries(
                    [row], {}, console_recovery.ConsoleRetryLookup(console, now=now), client)
                self.assertEqual(stats["resolved"], expected)
                self.assertEqual(client.query_job.call_count, expected)
                if expected:
                    self.assertEqual(row["resolution"]["retryEvidence"]["kind"], "followed_instance")

    def test_console_authorization_expired_or_wrong_app_never_resolves(self):
        row = anomaly("old")
        console, client = Mock(), Mock()
        def expired(*args):
            raise LoginExpired()
            yield
        console.iter_application_history.side_effect = expired
        _, stats = recovery.reconcile_console_retries([row], {}, console_recovery.ConsoleRetryLookup(console), client)
        self.assertEqual(stats["state"], "expired")
        client.query_job.assert_not_called()
        lookup = Mock()
        lookup.find.return_value = ({"old": {"jobUuid": "retry"}}, "checked")
        client.query_job.return_value = {**job("retry"), "robotUuid": "another-app"}
        _, stats = recovery.reconcile_console_retries([row], {}, lookup, client)
        self.assertEqual(stats["queryFailed"], 1)
        self.assertFalse(row["resolved"])

    def test_manual_sync_persists_console_recovery_without_rewriting_original_status(self):
        row = anomaly("old")
        console, client = Mock(), Mock()
        console.iter_application_history.return_value = [
            {"jobUuid": "old", "sceneInstUuid": "original", "robotClientUuid": "machine"}]
        console.iter_instance_jobs.return_value = [{"jobUuid": "old", "retryList": [{"jobUuid": "retry"}]}]
        client.query_job.side_effect = lambda uid: job(uid, "stopped" if uid == "old" else "finish")
        with tempfile.TemporaryDirectory() as folder, patch.object(storage, "DATA_DIR", Path(folder)), \
             patch.object(storage, "ensure_layout"), patch.object(monitor, "load_settings", return_value={}), \
             patch.object(monitor, "YingdaoClient", return_value=client):
            storage.write_ndjson("anomalies.ndjson", [row])
            storage.write_json("run_records.json", [job("old", "error")])
            result = monitor.sync_pending(console=console)
            saved = storage.read_ndjson("anomalies.ndjson")[0]
            self.assertEqual(saved["job"], row["job"])
            self.assertEqual(saved["resolution"]["successJobUuid"], "retry")
            self.assertEqual([r["jobUuid"] for r in storage.read_json("run_records.json", [])], ["old"])
        self.assertEqual(result["recoverySync"]["resolved"], 1)
        self.assertEqual(result["consoleRetrySync"]["resolved"], 1)
        client.retry_job.assert_not_called()

    def test_console_token_is_received_from_pipe_and_cleared_after_sync(self):
        with patch.object(cli.sys, "stdin", StringIO("fixture-session")), \
             patch.object(cli, "ConsoleSession") as create, \
             patch.object(cli, "sync_pending", return_value={"ok": True}) as sync, patch.object(cli, "_print") as output:
            self.assertEqual(cli.main(["sync", "--console-stdin"]), 0)
        create.assert_called_once_with("fixture-session")
        sync.assert_called_once_with(console=create.return_value)
        create.return_value.clear.assert_called_once()
        output.assert_called_once_with({"ok": True})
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

    def test_eligible_requires_attention_and_unmarked_handling(self):
        rows = [anomaly(str(i)) for i in range(7)]
        for row, value in zip(rows[:4], ["pending", "", None, "missing"]):
            if value == "missing": row.pop("handlingStatus")
            else: row["handlingStatus"] = value
        rows[4]["needsAttention"] = False
        rows[5]["handlingStatus"] = "ignored"
        rows[6]["resolved"] = True
        client = Mock()
        client.query_job.side_effect = lambda uid: job(uid, "error")
        recovery.reconcile_pending(rows, [], {}, client)
        self.assertEqual({c.args[0] for c in client.query_job.call_args_list}, {"0", "1", "2", "3"})

    def test_fifty_records_are_all_checked_newest_first_without_queue(self):
        rows = [anomaly(str(i)) for i in range(50)]
        for i, row in enumerate(rows): row["job"]["triggerTime"] = f"2026-10-10 10:{i:02d}:00"
        client = Mock()
        client.query_job.side_effect = lambda uid: job(uid, "error")
        queue = {"remaining": ["0"]}
        _, stats = recovery.reconcile_pending(rows, [], {}, client, queue)
        self.assertEqual([c.args[0] for c in client.query_job.call_args_list], [str(i) for i in reversed(range(50))])
        self.assertEqual(stats["deferred"], 0)
        self.assertEqual(queue["remaining"], [])

    def test_fifty_one_rotates_after_failure_and_new_records_do_not_starve_tail(self):
        rows = [anomaly(str(i)) for i in range(51)]
        for i, row in enumerate(rows): row["job"]["triggerTime"] = f"2026-10-10 10:{i:02d}:00"
        client = Mock()
        client.query_job.side_effect = RuntimeError("offline")
        queue = {}
        _, stats = recovery.reconcile_pending(rows, [], {}, client, queue)
        self.assertEqual(stats["queried"], 50)
        self.assertEqual(queue["remaining"], ["0"])
        # Simulate restart and a new anomaly arriving ahead of the remaining old one.
        queue = json.loads(json.dumps(queue))
        new = anomaly("new")
        new["job"]["triggerTime"] = "2026-10-10 11:00:00"
        rows.append(new)
        client.reset_mock()
        recovery.reconcile_pending(rows, [], {}, client, queue)
        self.assertEqual([c.args[0] for c in client.query_job.call_args_list], ["0"])
        client.reset_mock()
        recovery.reconcile_pending(rows, [], {}, client, queue)
        self.assertEqual(client.query_job.call_args_list[0].args[0], "new")

    def test_queue_skips_records_handled_since_previous_round(self):
        rows = [anomaly(str(i)) for i in range(53)]
        queue = {"remaining": ["0", "1", "2"]}
        rows[0]["handlingStatus"] = "ignored"
        client = Mock()
        client.query_job.side_effect = lambda uid: job(uid, "error")
        recovery.reconcile_pending(rows, [], {}, client, queue)
        self.assertEqual([c.args[0] for c in client.query_job.call_args_list], ["1", "2"])

    def test_changed_batch_size_preserves_rotation_and_full_sync_bypasses_it(self):
        rows = [anomaly(str(i)) for i in range(7)]
        queue = {}
        client = Mock()
        client.query_job.side_effect = lambda uid: job(uid, "error")
        recovery.reconcile_pending(rows, [], {}, client, queue, batch_size=2)
        self.assertEqual(client.query_job.call_count, 2)
        remaining = list(queue["remaining"])
        client.reset_mock()
        recovery.reconcile_pending(rows, [], {}, client, queue, batch_size=3)
        self.assertEqual([c.args[0] for c in client.query_job.call_args_list], remaining[:3])
        client.reset_mock()
        recovery.reconcile_pending(rows, [], {}, client, queue, batch_size=10)
        self.assertEqual(client.query_job.call_count, 7)
        self.assertEqual(queue["remaining"], [])
        client.reset_mock()
        recovery.reconcile_pending(rows, [], {}, client, queue, full=True, batch_size=1)
        self.assertEqual(client.query_job.call_count, 7)

    def test_full_sync_ignores_batch_limit_and_clears_rotation(self):
        rows = [anomaly(str(i)) for i in range(75)]
        client = Mock()
        client.query_job.side_effect = lambda uid: job(uid)
        queue = {"remaining": ["0"]}
        _, stats = recovery.reconcile_pending(rows, [], {}, client, queue, full=True)
        self.assertEqual(stats["resolved"], 75)
        self.assertEqual(stats["deferred"], 0)
        self.assertEqual(client.query_job.call_count, 75)
        self.assertEqual(queue["remaining"], [])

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
    def test_cli_save_failure_preserves_record_and_reports_diagnostic(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(storage, "DATA_DIR", Path(directory)), patch.object(storage, "ensure_layout"), patch.object(cli, "_print") as output:
            original = anomaly()
            storage.write_ndjson("anomalies.ndjson", [original])
            with patch.object(storage.os, "replace", side_effect=PermissionError(13, "synthetic-sensitive-message")), patch.object(storage, "WRITE_RETRY_SECONDS", 0):
                self.assertEqual(cli.main(["handle", "--job", "day-10", "--value", "resolved"]), 1)
            self.assertEqual(storage.read_ndjson("anomalies.ndjson"), [original])
            diagnostic = storage.read_ndjson("operation_errors.ndjson")[0]
            self.assertEqual(diagnostic["source"], "cli:handle")
            self.assertIn(diagnostic["id"], output.call_args.args[0]["error"])
            self.assertNotIn("synthetic-sensitive-message", json.dumps(diagnostic))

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

    def test_scan_persists_rotation_only_after_anomalies_saved(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(storage, "DATA_DIR", Path(directory)), patch.object(storage, "ensure_layout"), patch.object(monitor, "housekeeping"), patch.object(monitor, "load_settings", return_value={}), patch.object(monitor, "YingdaoClient") as factory:
            storage.write_ndjson("anomalies.ndjson", [anomaly(str(i)) for i in range(51)])
            factory.return_value.list_jobs.return_value = []
            factory.return_value.query_job.side_effect = RuntimeError("offline")
            monitor.run_scan(force=True, analyze_ai=False)
            queue = storage.read_json("recovery_queue.json", {})
            self.assertEqual(len(queue["remaining"]), 1)
            failed_id = queue["remaining"][0]
            factory.return_value.query_job.reset_mock()
            with patch.object(monitor, "write_ndjson", side_effect=OSError("disk failure")):
                with self.assertRaises(OSError): monitor.run_scan(force=True, analyze_ai=False)
            self.assertEqual(storage.read_json("recovery_queue.json", {}), queue)
            self.assertEqual(factory.return_value.query_job.call_args.args[0], failed_id)

    def test_manual_sync_preserves_concurrent_handling_and_does_not_scan_or_ai(self):
        self.enterContext(patch.object(monitor, "load_settings", return_value={"yingdao_connection": "key"}))
        with tempfile.TemporaryDirectory() as directory, patch.object(storage, "DATA_DIR", Path(directory)), patch.object(storage, "ensure_layout"), patch.object(monitor, "YingdaoClient") as factory, patch.object(monitor, "analyze") as ai:
            storage.write_ndjson("anomalies.ndjson", [anomaly("a"), anomaly("b"), anomaly("c")])
            storage.write_json("monitor_state.json", {"completedThrough": "keep"})
            def query(uid):
                if uid == "a":
                    with storage.anomaly_transaction():
                        live = storage.read_ndjson("anomalies.ndjson")
                        apply_handling_status(live, "a", "ignored")
                        storage.write_ndjson("recycle_bin.ndjson", [live[1]])
                        storage.write_ndjson("anomalies.ndjson", [live[0], live[2]])
                return job(uid)
            factory.return_value.query_job.side_effect = query
            result = monitor.sync_pending()
            saved = {r["job"]["jobUuid"]: r for r in storage.read_ndjson("anomalies.ndjson")}
            self.assertEqual(saved["a"]["handlingStatus"], "ignored")
            self.assertNotIn("b", saved)
            self.assertTrue(saved["c"]["resolved"])
            self.assertEqual(saved["c"]["resolution"]["source"], "manual_sync")
            self.assertEqual(storage.read_json("monitor_state.json", {}), {"completedThrough": "keep"})
            factory.return_value.list_jobs.assert_not_called()
            factory.return_value.retry_job.assert_not_called()
            ai.assert_not_called()
            self.assertEqual(result["recoverySync"]["eligible"], 3)
            self.assertEqual(result["recoverySync"]["resolved"], 1)

    def test_sync_cli_dispatches_without_force_scan(self):
        with patch.object(cli, "sync_pending", return_value={"ok": True}) as sync, patch.object(cli, "_print"):
            self.assertEqual(cli.main(["sync"]), 0)
            sync.assert_called_once_with()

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

    def test_conditional_handling_rejects_changed_revision_without_overwriting(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(storage, "DATA_DIR", Path(directory)), patch.object(storage, "ensure_layout"), patch.object(cli, "_print"):
            row = anomaly(handling="resolved")
            row["handlingUpdatedAt"] = "new-version"
            storage.write_ndjson("anomalies.ndjson", [row])
            args = ["handle", "--job", "day-10", "--value", "pending", "--expected", "resolved", "--expected-updated-at", "old-version"]
            self.assertEqual(cli.main(args), 1)
            self.assertEqual(storage.read_ndjson("anomalies.ndjson"), [row])
            args[-1] = "new-version"
            self.assertEqual(cli.main(args), 0)
            saved = storage.read_ndjson("anomalies.ndjson")[0]
            self.assertEqual(saved["handlingStatus"], "pending")
            self.assertNotEqual(saved["handlingUpdatedAt"], "new-version")


class ApiValidationTests(unittest.TestCase):
    def test_http_business_code_success_and_data_must_all_be_valid(self):
        client = yingdao.YingdaoClient.__new__(yingdao.YingdaoClient)
        client.base = "https://example.invalid"
        client._token = "test-only"
        client._refresh_at = float("inf")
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
