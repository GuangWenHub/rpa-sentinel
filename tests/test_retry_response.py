import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError, URLError

from rpa_monitor import retry, storage, yingdao


class RetryResponseTests(unittest.TestCase):
    def seed_chain(self, modes):
        storage.write_json("retry_chains.json", {"original": {"root_job_uuid": "original", "current_job_uuid": "child",
                          "attempts": len(modes), "history": [{"mode": mode, "job_uuid": "original", "new_job_uuid": "child"} for mode in modes]}})

    def test_manual_retry_remains_available_after_ai_limit(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(storage, "DATA_DIR", Path(folder)), patch.object(storage, "ensure_layout"), patch.object(retry, "YingdaoClient") as factory:
            self.seed_chain(["ai_auto", "ai_auto"])
            factory.return_value.retry_job.return_value = {}
            self.assertTrue(retry.manual_retry({"jobUuid": "child"}, {"max_auto_retries": 2})["accepted"])
            self.assertEqual(retry.automatic_retry_count("child"), 2)
            self.assertEqual(retry.retry_count("child"), 3)
            factory.return_value.retry_job.assert_called_once_with("child")

    def test_manual_history_does_not_consume_ai_quota_but_auto_still_stops(self):
        settings = {"max_auto_retries": 2}
        allowed = {"allow_retry": True, "evidence_sufficient": True}
        job = {"jobUuid": "child", "taskName": "daily", "robotUuid": "app"}
        success = {"jobUuid": "recent", "taskName": "daily", "status": "finish"}
        with tempfile.TemporaryDirectory() as folder, patch.object(storage, "DATA_DIR", Path(folder)), patch.object(storage, "ensure_layout"), patch.object(retry, "YingdaoClient") as factory:
            self.seed_chain(["manual"] * 10)
            factory.return_value.retry_job.return_value = {}
            self.assertTrue(retry.automatic_retry(job, settings, [success], allowed)["accepted"])
            self.assertTrue(retry.automatic_retry(job, settings, [success], allowed)["accepted"])
            blocked = retry.automatic_retry(job, settings, [success], allowed)
            self.assertFalse(blocked["accepted"])
            self.assertIn("已达到最大自动重试次数", blocked["blocked_reasons"])
            self.assertEqual(factory.return_value.retry_job.call_count, 2)
            self.assertEqual(retry.retry_count("child"), 12)

    def test_legacy_unknown_modes_and_missing_history_remain_conservative(self):
        self.assertEqual(retry._automatic_count({"attempts": 4, "history": [{"mode": "manual"}, {}, {"mode": "ai_auto"}]}), 3)
        self.assertEqual(retry._automatic_count({"attempts": 2}), 2)

    def client(self):
        client = yingdao.YingdaoClient.__new__(yingdao.YingdaoClient)
        client.base = "https://example.invalid"
        client._token = "test-only"
        client._refresh_at = float("inf")
        return client

    def response(self, payload, http=200):
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.getcode.return_value = http
        response.read.return_value = json.dumps(payload).encode("utf-8")
        return response

    def test_successful_empty_retry_ack_is_saved_once_and_keeps_original_id(self):
        for payload in ({"success": True, "code": 200}, {"success": True, "code": 0, "data": None},
                        {"success": True, "code": 200, "data": {}}):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as folder, \
                 patch.object(storage, "DATA_DIR", Path(folder)), patch.object(storage, "ensure_layout"), \
                 patch.object(retry, "YingdaoClient", return_value=self.client()), \
                 patch.object(yingdao, "urlopen", return_value=self.response(payload)) as send:
                result = retry.manual_retry({"jobUuid": "original"}, {})
                self.assertTrue(result["accepted"])
                self.assertEqual(result["new_job_uuid"], "")
                chain = storage.read_json("retry_chains.json", {})["original"]
                self.assertEqual(chain["attempts"], 1)
                self.assertEqual(chain["current_job_uuid"], "original")
                self.assertEqual(len(chain["history"]), 1)
                send.assert_called_once()

    def test_returned_new_execution_id_is_preserved(self):
        payload = {"success": True, "code": 200, "data": {"newJobUuid": "new-run"}}
        with tempfile.TemporaryDirectory() as folder, patch.object(storage, "DATA_DIR", Path(folder)), \
             patch.object(storage, "ensure_layout"), patch.object(retry, "YingdaoClient", return_value=self.client()), \
             patch.object(yingdao, "urlopen", return_value=self.response(payload)):
            result = retry.manual_retry({"jobUuid": "original"}, {})
            self.assertEqual(result["new_job_uuid"], "new-run")
            self.assertEqual(storage.read_json("retry_chains.json", {})["original"]["current_job_uuid"], "new-run")

    def test_http_or_business_failure_still_fails_and_does_not_save_a_retry(self):
        for http, payload in ((503, {"success": True, "code": 200}),
                              (200, {"success": False, "code": 200}),
                              (200, {"success": True, "code": 500})):
            with self.subTest(http=http, payload=payload), tempfile.TemporaryDirectory() as folder, \
                 patch.object(storage, "DATA_DIR", Path(folder)), patch.object(storage, "ensure_layout"), \
                 patch.object(retry, "YingdaoClient", return_value=self.client()), \
                 patch.object(yingdao, "urlopen", return_value=self.response(payload, http)) as send:
                with self.assertRaises(RuntimeError):
                    retry.manual_retry({"jobUuid": "original"}, {})
                self.assertEqual(storage.read_json("retry_chains.json", {}), {})
                send.assert_called_once()

    def test_query_endpoints_still_require_data(self):
        for payload in ({"success": True, "code": 200}, {"success": True, "code": 200, "data": None}):
            with self.subTest(payload=payload), patch.object(yingdao, "urlopen", return_value=self.response(payload)):
                with self.assertRaisesRegex(RuntimeError, "data"):
                    self.client().query_job("original")
                with self.assertRaisesRegex(RuntimeError, "data"):
                    self.client().list_jobs("2026-10-20 00:00:00", "2026-10-20 01:00:00")

    def test_list_recovers_transient_error_and_limit_at_current_cursor(self):
        page = self.response({"success": True, "code": 200, "data": {
            "dataList": [{"jobUuid": "a", "status": "finish"}], "hasData": True, "nextId": "cursor"}})
        last = self.response({"success": True, "code": 200, "data": {
            "dataList": [{"jobUuid": "b", "status": "finish"}], "hasData": False}})
        outage = HTTPError("https://example.invalid", 503, "private", {"Retry-After": "8"}, None)
        blocked = self.response({"success": False, "code": 429})
        wait, budget = Mock(), Mock()
        with patch.object(yingdao, "urlopen", side_effect=[page, outage, blocked, last]) as send:
            rows = self.client().list_jobs("start", "end", before_request=budget, rate_wait=wait)
        self.assertEqual([row["jobUuid"] for row in rows], ["a", "b"])
        self.assertEqual([json.loads(c.args[0].data)["cursorId"] for c in send.call_args_list],
                         ["", "cursor", "cursor", "cursor"])
        self.assertEqual(wait.call_args_list, [call("8", 0, transient=True), call(None, 1)])
        self.assertEqual(budget.call_count, 4)

    def test_timeout_retry_budget_is_shared_and_never_repeats_mutation(self):
        wait = Mock()
        with patch.object(yingdao, "urlopen", side_effect=URLError(TimeoutError("private"))) as send:
            with self.assertRaisesRegex(yingdao.OpenAPIError, "暂时不可用") as error:
                self.client().list_jobs("start", "end", rate_wait=wait)
            self.assertNotIn("private", str(error.exception))
            self.assertEqual(send.call_count, 3)
            self.assertEqual(wait.call_count, 2)
            send.reset_mock()
            with self.assertRaises(yingdao.OpenAPIError):
                self.client().retry_job("original")
            send.assert_called_once()

    def test_read_rejects_invalid_envelopes_and_omits_server_text(self):
        for payload in ({"success": True, "data": {}}, {"success": "false", "code": 200, "data": {}},
                        {"success": False, "code": 40301, "message": "private"},
                        {"success": False, "code": "private", "msg": "private"}):
            with self.subTest(payload=payload), patch.object(yingdao, "urlopen", return_value=self.response(payload)) as send:
                with self.assertRaises(yingdao.OpenAPIError) as error:
                    self.client().list_jobs("start", "end", rate_wait=Mock())
                self.assertNotIn("private", str(error.exception))
                if payload.get("code") == 40301:
                    self.assertIn("40301", str(error.exception))
                send.assert_called_once()

    def test_token_redirect_and_transport_errors_do_not_echo_the_query_or_issue_a_write(self):
        client = self.client()
        client._token, client.key_id, client.key_secret = "", "test-id", "test-secret"
        blocked = HTTPError("https://example.invalid/?accessKeySecret=test-secret", 302, "test-secret",
                            {"Location": "https://other.invalid"}, None)
        for failure in (blocked, URLError("test-secret"), ValueError("unexpected test-secret")):
            with self.subTest(kind=type(failure).__name__), patch.object(yingdao, "urlopen", side_effect=failure) as send:
                with self.assertRaises(yingdao.OpenAPIError) as error:
                    client.retry_job("fixture")
                self.assertTrue(error.exception.auth)
                self.assertNotIn("test-secret", str(error.exception))
                send.assert_called_once()
                self.assertEqual(send.call_args.args[0].get_method(), "GET")

    def test_http_auth_rejection_differs_from_business_code_and_discloses_no_input(self):
        client = self.client()
        client._token, client.key_id, client.key_secret = "", "test-id", "test-secret"
        with patch.object(yingdao, "urlopen", return_value=self.response({}, http=400)):
            with self.assertRaisesRegex(yingdao.OpenAPIError, "HTTP 400") as failure:
                client.token()
        self.assertNotIn("test-secret", str(failure.exception))

    def test_failure_issuing_token_does_not_refresh_again(self):
        client = self.client()
        client._token, client.key_id, client.key_secret = "", "test-id", "test-secret"
        rejected = self.response({"success": False, "code": 401, "message": "private"})
        with patch.object(yingdao, "urlopen", return_value=rejected) as send:
            with self.assertRaisesRegex(yingdao.OpenAPIError, "鉴权失败.*401"):
                client.list_jobs("start", "end", rate_wait=Mock())
            send.assert_called_once()
