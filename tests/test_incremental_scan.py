import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from rpa_monitor import monitor, storage
from rpa_monitor.yingdao import OpenAPIError, YingdaoClient

NOW = datetime(2026, 10, 10, 13, 0, tzinfo=timezone(timedelta(hours=8)))


class FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW if tz is None else NOW.astimezone(tz)


def job(index, status="finish"):
    return {"jobUuid": str(index), "status": status, "taskName": "daily-task",
            "robotUuid": "app", "triggerTime": "2026-10-10 12:52:00"}


def page(rows, more=False, cursor=""):
    return {"data": {"dataList": rows, "hasData": more, "nextId": cursor}}


def client_with_pages(pages):
    client = YingdaoClient.__new__(YingdaoClient)
    client._post = Mock(side_effect=pages)
    return client


class PaginationTests(unittest.TestCase):
    def test_expired_or_limited_openapi_page_retries_the_same_cursor(self):
        client = client_with_pages([page([job(1)], True, "p1"), OpenAPIError(401),
                                    OpenAPIError(429, retry_after="15"), page([job(2)])])
        client._token = "test-only"
        wait = Mock()
        rows = client.list_jobs("begin", "end", rate_wait=wait)
        self.assertEqual([row["jobUuid"] for row in rows], ["1", "2"])
        self.assertEqual([call.args[1]["cursorId"] for call in client._post.call_args_list], ["", "p1", "p1", "p1"])
        self.assertEqual(client._token, "")
        wait.assert_called_once_with("15", 0)

    def test_openapi_refreshes_before_reported_expiry(self):
        client = YingdaoClient.__new__(YingdaoClient)
        client.base, client.key_id, client.key_secret = "https://example.invalid", "test-id", "test+only"
        client._token, client._refresh_at = "", 0
        clock = Mock(return_value=100)
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.getcode.return_value = 200
        response.read.side_effect = [json.dumps({"success": True, "code": 200, "data": {
            "accessToken": token, "expiresIn": 120}}).encode() for token in ("first", "second")]
        with patch("rpa_monitor.yingdao.monotonic", clock), \
             patch("rpa_monitor.yingdao.urlopen", return_value=response) as send:
            self.assertEqual(client.token(), "first")
            clock.return_value = 207
            self.assertEqual(client.token(), "first")
            clock.return_value = 208
            self.assertEqual(client.token(), "second")
            self.assertEqual(send.call_count, 2)
            for attempt in send.call_args_list:
                request = attempt.args[0]
                self.assertEqual(request.get_method(), "GET")
                self.assertIsNone(request.data)
                url = urlsplit(request.full_url)
                self.assertEqual((url.scheme, url.netloc, url.path),
                                 ("https", "example.invalid", "/oapi/token/v2/token/create"))
                self.assertEqual(parse_qs(url.query), {"accessKeyId": ["test-id"], "accessKeySecret": ["test+only"]})
                self.assertEqual(request.get_header("Cache-control"), "no-store")
                self.assertFalse(request.has_header("Authorization"))

    def test_more_than_fifty_rows_are_read_and_overlapping_ids_deduplicated(self):
        client = client_with_pages([page([job(i) for i in range(100)], True, "p1"),
                                    page([job(i) for i in range(95, 120)], False, "p2")])
        rows = client.list_jobs("begin", "end", full=True)
        self.assertEqual(len(rows), 120)
        self.assertEqual(len({r["jobUuid"] for r in rows}), 120)
        self.assertEqual(client.last_list_pages, 2)
        calls = client._post.call_args_list
        self.assertEqual(calls[1].args[1]["cursorId"], "p1")
        for call in calls:
            self.assertEqual(call.args[1]["triggerTimeBegin"], "begin")
            self.assertEqual(call.args[1]["triggerTimeEnd"], "end")
            self.assertEqual(call.args[1]["size"], 100)

    def test_numeric_cursor_is_forwarded_and_cross_type_repeats_are_rejected(self):
        client = client_with_pages([page([job(1)], True, 12345), page([job(2)])])
        self.assertEqual(len(client.list_jobs("begin", "end")), 2)
        self.assertEqual(client._post.call_args_list[1].args[1]["cursorId"], 12345)
        repeated = client_with_pages([page([job(1)], True, 12345), page([job(2)], True, "12345")])
        with self.assertRaises(RuntimeError):
            repeated.list_jobs("begin", "end")

    def test_overlapping_pages_preserve_each_error_before_same_id_finish(self):
        one = {**job(1, "error"), "endTime": "2026-10-10 12:55:00", "remark": "首次"}
        two = {**one, "endTime": "2026-10-10 13:03:00", "remark": "再次"}
        client = client_with_pages([page([one], True, "x"), page([one, two], True, "y"), page([job(1)])])
        current, = client.list_jobs("begin", "end")
        self.assertEqual(current["status"], "finish")
        self.assertEqual([e["summary"] for e in current["failureEvents"]], ["首次", "再次"])

    def test_empty_terminal_page_is_successful(self):
        client = client_with_pages([page([])])
        self.assertEqual(client.list_jobs("begin", "end"), [])

    def test_missing_repeated_or_cyclic_cursor_is_a_failure(self):
        for pages in [
            [page([job(1)], True)],
            [page([job(1)], True, "p1"), page([job(2)], True, "p1")],
            [page([job(1)], True, "p1"), page([job(2)], True, "p2"), page([job(3)], True, "p1")],
            [page([], True, "p1")],
        ]:
            with self.subTest(pages=len(pages)):
                with self.assertRaises(RuntimeError):
                    client_with_pages(pages).list_jobs("begin", "end")

    def test_malformed_page_or_record_cannot_be_treated_as_complete(self):
        for invalid in [{"data": {}}, {"data": []}, {"data": {"dataList": [], "hasData": "false"}},
                        page([{}]), page([{"jobUuid": "a"}]), page([None])]:
            with self.subTest(invalid=invalid):
                with self.assertRaises(RuntimeError):
                    client_with_pages([invalid]).list_jobs("begin", "end")


class ScanWindowTests(unittest.TestCase):
    def test_legacy_truncated_checkpoint_is_not_used(self):
        begin, end, first = monitor._scan_window({"lastScanAt": NOW.isoformat(), "fullScanDate": "2026-10-10"}, NOW)
        self.assertTrue(first)
        self.assertEqual(begin, datetime(2026, 10, 9, 17, 30, tzinfo=NOW.tzinfo))
        self.assertEqual(end, NOW)

    def test_checkpoint_has_five_minute_overlap_even_after_multiple_days(self):
        previous = NOW - timedelta(days=3)
        begin, end, first = monitor._scan_window({"completedThrough": previous.isoformat()}, NOW)
        self.assertFalse(first)
        self.assertEqual(begin, previous - timedelta(minutes=5))
        self.assertEqual(end, NOW)

    def test_timezone_conversion_and_second_precision(self):
        begin, end, _ = monitor._scan_window({"completedThrough": "2026-10-10T04:50:00Z"}, NOW.replace(microsecond=900000))
        self.assertEqual(begin.hour, 12)
        self.assertEqual(begin.minute, 45)
        self.assertEqual(end.microsecond, 0)

    def test_invalid_or_future_checkpoint_fails_without_silently_skipping(self):
        for point in ["invalid", (NOW + timedelta(hours=1)).isoformat()]:
            with self.assertRaises(RuntimeError):
                monitor._scan_window({"completedThrough": point}, NOW)


class IncrementalScanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        for patcher in [patch.object(storage, "DATA_DIR", Path(self.temp.name)),
                        patch.object(storage, "ensure_layout"), patch.object(monitor, "housekeeping"),
                        patch.object(monitor, "datetime", FixedDateTime),
                        patch.object(monitor, "load_settings", return_value={})]:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.initial_state = {"completedThrough": (NOW - timedelta(minutes=10)).isoformat(), "lastScanAt": "old", "otherField": "preserved"}
        storage.write_json("monitor_state.json", self.initial_state)

    def test_two_pages_save_all_records_and_one_new_error_notice(self):
        client = client_with_pages([page([job(i, "error" if i == 0 else "finish") for i in range(100)], True, "p1"),
                                    page([job(i) for i in range(95, 120)], False, "p2")])
        client.query_job = Mock(return_value=job(0, "error"))
        with patch.object(monitor, "YingdaoClient", return_value=client):
            result = monitor.run_scan(force=True, analyze_ai=False)
        self.assertEqual(result["fetched"], 120)
        self.assertEqual(result["scanWindow"]["pages"], 2)
        self.assertEqual(result["scanWindow"]["begin"], (NOW - timedelta(minutes=15)).isoformat())
        self.assertEqual(len(storage.read_json("run_records.json", [])), 120)
        self.assertEqual(len(storage.read_ndjson("anomalies.ndjson")), 1)
        self.assertEqual(len(result["notifications"]), 1)
        saved = storage.read_json("monitor_state.json", {})
        self.assertEqual(saved["completedThrough"], NOW.isoformat())
        self.assertEqual(saved["otherField"], "preserved")
        client._post = Mock(side_effect=[page([job(i, "error" if i == 0 else "finish") for i in range(100)], True, "p1"),
                                       page([job(i) for i in range(95, 120)], False, "p2")])
        with patch.object(monitor, "YingdaoClient", return_value=client):
            again = monitor.run_scan(force=True, analyze_ai=False)
        self.assertEqual(again["notifications"], [])
        self.assertEqual(len(storage.read_ndjson("anomalies.ndjson")), 1)

    def test_second_page_failure_preserves_checkpoint_then_retry_covers_same_range(self):
        client = client_with_pages([page([job(i) for i in range(100)], True, "p1"), RuntimeError("offline")])
        with patch.object(monitor, "YingdaoClient", return_value=client):
            with self.assertRaises(RuntimeError):
                monitor.run_scan(force=True, analyze_ai=False)
        self.assertEqual(storage.read_json("monitor_state.json", {}), self.initial_state)
        self.assertEqual(storage.read_json("run_records.json", []), [])
        first_begin = client._post.call_args_list[0].args[1]["triggerTimeBegin"]
        client._post = Mock(side_effect=[page([job(i) for i in range(100)], True, "p1"), page([job(i) for i in range(100, 120)])])
        with patch.object(monitor, "YingdaoClient", return_value=client):
            result = monitor.run_scan(force=True, analyze_ai=False)
        self.assertEqual(client._post.call_args_list[0].args[1]["triggerTimeBegin"], first_begin)
        self.assertEqual(result["fetched"], 120)

    def test_cursor_failure_does_not_advance_checkpoint(self):
        client = client_with_pages([page([job(1)], True, "p1"), page([job(2)], True, "p1")])
        with patch.object(monitor, "YingdaoClient", return_value=client):
            with self.assertRaises(RuntimeError):
                monitor.run_scan(force=True, analyze_ai=False)
        self.assertEqual(storage.read_json("monitor_state.json", {}), self.initial_state)

    def test_record_or_status_save_failure_does_not_advance_checkpoint(self):
        for name in ["run_records.json", "monitor_status.json", "anomalies.ndjson", "monitor_state.json"]:
            with self.subTest(name=name):
                storage.write_json("monitor_state.json", self.initial_state)
                client = client_with_pages([page([job(1)])])
                real_json, real_ndjson = monitor.write_json, monitor.write_ndjson
                def write_json(file, value):
                    if file == name:
                        raise OSError("save failed")
                    return real_json(file, value)
                def write_ndjson(file, value):
                    if file == name:
                        raise OSError("save failed")
                    return real_ndjson(file, value)
                with patch.object(monitor, "YingdaoClient", return_value=client), patch.object(monitor, "write_json", side_effect=write_json), patch.object(monitor, "write_ndjson", side_effect=write_ndjson):
                    with self.assertRaises(OSError):
                        monitor.run_scan(force=True, analyze_ai=False)
                self.assertEqual(storage.read_json("monitor_state.json", {}), self.initial_state)

    def test_paused_scan_keeps_checkpoint_and_does_not_query(self):
        with patch.object(monitor, "load_settings", return_value={"paused": True}), patch.object(monitor, "YingdaoClient") as factory:
            result = monitor.run_scan()
        self.assertEqual(result["skipped"], "paused")
        factory.assert_not_called()
        self.assertEqual(storage.read_json("monitor_state.json", {}), self.initial_state)

    def test_empty_complete_range_advances_checkpoint(self):
        with patch.object(monitor, "YingdaoClient", return_value=client_with_pages([page([])])):
            result = monitor.run_scan(force=True, analyze_ai=False)
        self.assertEqual(result["fetched"], 0)
        self.assertEqual(storage.read_json("monitor_state.json", {})["completedThrough"], NOW.isoformat())

    def test_concurrent_newer_checkpoint_is_never_regressed(self):
        client = client_with_pages([page([])])
        newer = NOW + timedelta(minutes=1)
        real_write = monitor.write_json
        def write_json(name, value):
            if name == "monitor_status.json":
                state = copy.deepcopy(self.initial_state)
                state["completedThrough"] = newer.isoformat()
                storage.write_json("monitor_state.json", state)
            return real_write(name, value)
        with patch.object(monitor, "YingdaoClient", return_value=client), patch.object(monitor, "write_json", side_effect=write_json):
            monitor.run_scan(force=True, analyze_ai=False)
        self.assertEqual(storage.read_json("monitor_state.json", {})["completedThrough"], newer.isoformat())


if __name__ == "__main__":
    unittest.main()
