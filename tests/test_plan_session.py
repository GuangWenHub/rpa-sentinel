from http.client import IncompleteRead
import json
import unittest
from unittest.mock import MagicMock, Mock, call, patch
from urllib.error import HTTPError, URLError

from rpa_monitor import plan_timeout
from rpa_monitor.plan_timeout import ConsoleSession, ConsoleSessionCache, LoginExpired
from rpa_monitor.yingdao import YingdaoClient


class PlanSessionTests(unittest.TestCase):
    def test_read_round_cannot_send_updates_or_unrelated_console_requests(self):
        session = ConsoleSession("test-only", read_only=True)
        session._request_once = Mock()
        for path in (plan_timeout.UPDATE, plan_timeout.INSTANCE_JOBS_V5, "/other"):
            with self.assertRaises(PermissionError):
                session._request(path)
        session._request_once.assert_not_called()

    def test_retry_list_transport_uses_instance_and_machine_and_reads_every_page(self):
        session = ConsoleSession("synthetic-token")
        root = {"jobUuid": "a", "retryList": [{"jobUuid": "retry-a"}]}
        session._request = Mock(side_effect=[{"list": [root], "total": 2},
                                             {"list": [{"jobUuid": "b"}], "total": 2}])
        guard = Mock()
        self.assertEqual(list(session.iter_instance_jobs("scene", "machine", guard)),
                         [root, {"jobUuid": "b"}])
        self.assertEqual(guard.call_count, 2)
        self.assertEqual(session._request.call_args.kwargs["query"],
                         {"instUuid": "scene", "robotClientUuid": "machine", "page": 2, "size": 100})

    def test_task_history_uses_complete_actual_page_shape(self):
        client = object.__new__(YingdaoClient)
        client._post = Mock(side_effect=[
            {"data": {"pageDTO": {"page": 1, "total": 2}, "result": [{"taskUuid": "scene-a"}]}},
            {"data": {"pageDTO": {"page": 2, "total": 2}, "result": [{"taskUuid": "scene-b"}]}},
        ])
        guard = Mock()
        self.assertEqual([row["taskUuid"] for row in client.iter_task_runs("a", "b", guard)],
                         ["scene-a", "scene-b"])
        self.assertEqual(guard.call_count, 2)
        args = client._post.call_args.args
        self.assertEqual(args, ("/oapi/dispatch/v2/task/newest/list",
                                {"startTime": "a", "endTime": "b", "page": 2, "size": 100}))

    def test_protected_detail_uses_scene_instance_id(self):
        session = ConsoleSession("synthetic-token")
        session._request = Mock(return_value={"uuid": "scene-id"})
        session.read_task_instance("scene-id")
        session._request.assert_called_once_with("/api/dispatch/v3/scene/inst/process/detail",
                                                query={"sceneInstUuid": "scene-id"})

    def test_alternate_native_detail_uses_same_instance_and_does_not_mask_auth(self):
        session = ConsoleSession("synthetic-token")
        session._request = Mock(side_effect=[None, {"instUuid": "scene-id"}])
        self.assertEqual(session.read_task_instance("scene-id"), {"instUuid": "scene-id"})
        self.assertEqual(session._request.call_args.kwargs["query"], {"instUuid": "scene-id"})
        session._request = Mock(side_effect=LoginExpired())
        with self.assertRaises(LoginExpired):
            session.read_task_instance("scene-id")
        session._request.assert_called_once()

    def test_console_history_paginates_all_runs_instead_of_latest_per_plan(self):
        session = ConsoleSession("synthetic-token")
        session._request = Mock(side_effect=[
            {"page": {"total": 2}, "data": [{"uuid": "first", "sourceUuid": "plan"}]},
            {"page": {"total": 2}, "data": [{"uuid": "second", "sourceUuid": "plan"}]},
        ])
        rows = list(session.iter_task_history("begin", "end", lambda: None))
        self.assertEqual([row["taskUuid"] for row in rows], ["first", "second"])
        payload = session._request.call_args.kwargs["payload"]
        self.assertEqual(payload, {"page": 2, "size": 100, "isLast": False,
                                   "createTimeBegin": "begin", "createTimeEnd": "end"})

    def test_cached_lookup_resolves_unique_name_from_both_plan_states(self):
        session = ConsoleSession("synthetic-token")
        result = {"uuid": "plan-id", "name": "任务"}
        session._request = Mock(side_effect=[
            {"data": [{"uuid": "other", "name": "别的任务"}], "page": {"total": 1}},
            {"data": [result], "page": {"total": 1}},
            result,
        ])
        self.assertEqual(session.read_by_name("任务")["scheduleUuid"], "plan-id")
        self.assertEqual(session._request.call_args_list[-1].kwargs["query"], {"scheduleUuid": "plan-id"})

    def test_cached_lookup_refuses_ambiguous_name(self):
        session = ConsoleSession("synthetic-token")
        session._request = Mock(side_effect=[
            {"data": [{"uuid": "one", "name": "任务"}], "page": {"total": 1}},
            {"data": [{"uuid": "two", "name": "任务"}], "page": {"total": 1}},
        ])
        with self.assertRaisesRegex(RuntimeError, "多个同名计划"):
            session.read_by_name("任务")
        self.assertEqual(session._request.call_count, 2)

    def test_uses_server_expiry_and_discards_expired_session(self):
        cache = ConsoleSessionCache()
        cache.set("synthetic-token", 2000)
        cache.plans["测试"] = "test-id"
        with patch("rpa_monitor.plan_timeout.time", return_value=1999):
            self.assertEqual(cache.get(), "synthetic-token")
        with patch("rpa_monitor.plan_timeout.time", return_value=2000):
            self.assertEqual(cache.get(), "")
        self.assertEqual(cache.plans, {})

    def test_unknown_expiry_remains_reusable_and_new_token_clears_old_plans(self):
        cache = ConsoleSessionCache()
        cache.set("synthetic-token", None)
        self.assertEqual(cache.get(), "synthetic-token")
        cache.plans["测试"] = "test-id"
        cache.set("next-synthetic-token", None)
        self.assertFalse(cache.plans)

    def test_http_success_with_expired_business_status_clears_token(self):
        session = ConsoleSession("synthetic-token")
        response = Mock(status=200)
        response.read.return_value = b'{"success":false,"code":401}'
        context = session._opener.open = Mock()
        manager = context.return_value
        manager.__enter__ = Mock(return_value=response)
        manager.__exit__ = Mock(return_value=False)
        with self.assertRaises(LoginExpired):
            session.read("test-id")
        with self.assertRaises(ValueError):
            session.read("test-id")


class PlanTimeoutConnectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_browser_connection_is_reused_and_cleared_explicitly(self):
        from app.plan_timeout_page import PlanTimeoutPage
        cache = ConsoleSessionCache()
        bridge = Mock()
        bridge.result.return_value = {"session": {"token": "synthetic-token", "expiresAt": None}}
        with patch("app.plan_timeout_page.PlanBrowserBridge", return_value=bridge) as create_bridge:
            page = PlanTimeoutPage(cache=cache)
            with patch.object(page, "load_plans") as read:
                page.connect_browser()
                page.poll()
                read.assert_not_called()
                self.assertTrue(page.refresh.isEnabled())
            self.assertTrue(create_bridge.call_args.args[0]["authOnly"])
            create_bridge.assert_called_once()
            self.assertNotIn("synthetic-token", page.connection.text())
            self.assertEqual(cache.get(), "synthetic-token")
            page.clear_session()
            self.assertEqual(cache.get(), "")
            page.deleteLater()


class ConsoleHistoryTransportTests(unittest.TestCase):
    def setUp(self):
        self.session = ConsoleSession("synthetic-token")
        self.send = self.session._opener.open = Mock()
        self.wait = self.session.history_rate_wait = Mock()

    @staticmethod
    def response(payload):
        response = MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = json.dumps(payload).encode()
        return response

    @staticmethod
    def http_error(status):
        return HTTPError("https://example.invalid/private", status, "private", {"Retry-After": "7"}, None)

    def test_retry_only_current_filtered_history_page_with_shared_budget(self):
        def page(uid):
            return self.response({"success": True, "code": 200, "data": [{"uuid": uid}], "page": {"total": 2}})

        self.send.side_effect = [page("first"), URLError(TimeoutError("private")), self.http_error(429), page("last")]
        rows = list(self.session.iter_task_history("begin", "end", Mock(), plan_ids=("one", "two")))
        self.assertEqual([row["taskUuid"] for row in rows], ["first", "last"])
        self.assertEqual(self.wait.call_args_list, [call(None, 0, transient=True), call("7", 1)])
        requests = [c.args[0] for c in self.send.call_args_list]
        self.assertEqual({r.full_url for r in requests}, {plan_timeout.BASE + plan_timeout.TASK_HISTORY})
        payloads = [json.loads(r.data) for r in requests]
        self.assertEqual([p["page"] for p in payloads], [1, 2, 2, 2])
        self.assertEqual(payloads[1:], [payloads[1]] * 3)
        self.assertEqual(payloads[1]["scheduleUuidList"], ["one", "two"])
        self.assertFalse(payloads[1]["isLast"])

    def test_transient_detail_exhaustion_does_not_fall_back_to_another_endpoint(self):
        self.send.side_effect = [self.http_error(503), self.response({"code": "429"}), self.http_error(504)]
        with self.assertRaises(plan_timeout.ConsoleReadError) as error:
            self.session.read_task_instance("instance")
        self.assertEqual(error.exception.code, "504")
        self.assertTrue(error.exception.transient)
        self.assertNotIn("private", str(error.exception))
        self.assertEqual(self.wait.call_args_list, [call("7", 0, transient=True), call(None, 1)])
        expected = plan_timeout.BASE + plan_timeout.TASK_DETAIL + "?sceneInstUuid=instance"
        self.assertEqual([c.args[0].full_url for c in self.send.call_args_list], [expected] * 3)

    def test_partial_detail_response_retries_original_endpoint(self):
        partial = self.response({})
        partial.__enter__.return_value.read.side_effect = IncompleteRead(b"private")
        recovered = self.response({"success": True, "code": 200, "data": {"uuid": "instance"}})
        self.send.side_effect = [partial, recovered]
        self.assertEqual(self.session.read_task_instance("instance"), {"uuid": "instance"})
        self.wait.assert_called_once_with(None, 0, transient=True)
        expected = plan_timeout.BASE + plan_timeout.TASK_DETAIL + "?sceneInstUuid=instance"
        self.assertEqual([c.args[0].full_url for c in self.send.call_args_list], [expected, expected])

    def test_short_read_with_bytes_outstanding_cannot_be_accepted_as_success(self):
        partial = self.response({"success": True, "code": 200, "data": {"uuid": "instance"}})
        partial.__enter__.return_value.length = 25
        self.send.return_value = partial
        with self.assertRaises(plan_timeout.ConsoleReadError) as error:
            self.session.read_task_instance("instance")
        self.assertTrue(error.exception.transient)
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.wait.call_count, 2)

    def test_expiry_invalidates_connection_without_retry_or_fallback(self):
        for result in (self.http_error(401), self.response({"success": False, "code": "401", "message": "private"})):
            with self.subTest(result=type(result).__name__):
                session = ConsoleSession("synthetic-token")
                session.history_rate_wait = self.wait
                session._opener.open = Mock(side_effect=[result])
                with self.assertRaises(LoginExpired) as error:
                    session.read_task_instance("instance")
                self.assertNotIn("private", str(error.exception))
                self.assertNotIn("synthetic-token", str(error.exception))
                with self.assertRaises(ValueError):
                    session.read("plan")
                session._opener.open.assert_called_once()
                self.wait.assert_not_called()

    def test_permanent_errors_are_redacted_and_not_retried(self):
        for code, expected in ((403, "403"), ("private", None), ("1" * 30, None)):
            with self.subTest(code=code):
                self.send.reset_mock()
                self.send.return_value = self.response({"success": False, "code": code, "message": "private"})
                with self.assertRaises(plan_timeout.ConsoleReadError) as error:
                    if code == 403:
                        self.session.read_task_instance("instance")
                    else:
                        list(self.session.iter_application_history("begin", "end", Mock()))
                self.assertEqual(error.exception.code, expected)
                self.assertNotIn("private", str(error.exception))
                self.assertNotIn("synthetic-token", str(error.exception))
                self.send.assert_called_once()
                self.wait.assert_not_called()

    def test_update_is_sent_once_even_with_history_wait_enabled(self):
        plan = {"scheduleUuid": "plan", "type": "test"}
        for failure in (self.http_error(429), self.http_error(503), TimeoutError("private"), IncompleteRead(b"private"),
                        self.response({"success": False, "code": 429, "message": "private"})):
            with self.subTest(failure=type(failure).__name__):
                self.send.reset_mock()
                self.send.side_effect = [failure]
                with self.assertRaises(RuntimeError) as error:
                    self.session.submit_update(plan)
                self.assertNotIn("private", str(error.exception))
                self.send.assert_called_once()
                self.assertEqual(self.send.call_args.args[0].full_url, plan_timeout.BASE + plan_timeout.UPDATE)
                self.wait.assert_not_called()

    def test_non_history_endpoint_and_unconfigured_wait_do_not_retry(self):
        self.send.side_effect = ConnectionResetError("private")
        with self.assertRaises(plan_timeout.ConsoleReadError):
            list(self.session.iter_instance_jobs("instance", "client", Mock()))
        self.send.assert_called_once()
        self.wait.assert_not_called()
        self.send.reset_mock()
        self.session.history_rate_wait = None
        with self.assertRaises(plan_timeout.ConsoleReadError):
            list(self.session.iter_application_history("begin", "end", Mock()))
        self.send.assert_called_once()
