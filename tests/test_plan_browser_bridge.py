import unittest
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener
import json

from rpa_monitor.plan_browser_bridge import EXTENSION_ORIGIN, PlanBrowserBridge, record_plan


class BrowserBridgeTests(unittest.TestCase):
    def test_signed_read_rejects_wrong_lease_write_and_replay(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from unittest.mock import Mock
        from rpa_monitor.plan_browser_bridge import ReadBridge, BrowserUnavailable
        from rpa_monitor.plan_timeout import SCHEDULE_LIST, UPDATE
        key = Mock()
        key.sign.return_value = "signature"
        bridge = ReadBridge(port=0, identity=key)
        self.addCleanup(bridge.close)
        stop = Event()
        with self.assertRaises(PermissionError):
            bridge.exchange(UPDATE, {}, None, stop)
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(bridge.exchange, SCHEDULE_LIST, {}, None, stop, 2)
            challenge = {"challenge": "a" * 36}
            code, response = bridge.read_message("/read-next", challenge)
            self.assertEqual(code, 200)
            key.sign.assert_called_once_with(response["message"])
            request = json.loads(response["message"])
            self.assertEqual(request["challenge"], challenge["challenge"])
            reply = {**request, "result": {"code": "200", "success": True}}
            self.assertEqual(bridge.read_message("/read-result", {**reply, "owner": "fake"})[0], 409)
            self.assertEqual(bridge.read_message("/read-result", {**reply, "result": {"session": {}}})[0], 400)
            self.assertEqual(bridge.read_message("/read-active", reply)[0], 200)
            self.assertEqual(bridge.read_message("/read-result", reply)[0], 200)
            self.assertEqual(pending.result(timeout=2), reply["result"])
            self.assertEqual(bridge.read_message("/read-result", reply)[0], 409)
        stop.set()
        with self.assertRaises(BrowserUnavailable):
            bridge.exchange(SCHEDULE_LIST, {}, None, stop)

    def test_auto_session_rejects_update_or_changed_tab(self):
        from threading import Event
        from unittest.mock import Mock
        from rpa_monitor.plan_browser_bridge import BrowserReadSession, BrowserUnavailable
        from rpa_monitor.plan_timeout import SCHEDULE_LIST, UPDATE, LoginExpired, ConsoleReadError
        session = BrowserReadSession(Mock(), Event())
        with self.assertRaises(PermissionError):
            session._request(UPDATE)
        session.bridge.exchange.assert_not_called()
        session.recovered = recovered = Mock()
        session.bridge.exchange.side_effect = [
            {"code": "200", "success": False}, {"code": "manual"},
            {"code": "200", "success": True, "context": "doc-a", "data": []},
            {"code": "200", "success": True, "context": "doc-b", "data": []}]
        with self.assertRaises(ConsoleReadError):
            session._request(SCHEDULE_LIST)
        with self.assertRaises(BrowserUnavailable):
            session._request(SCHEDULE_LIST)
        recovered.assert_not_called()
        self.assertEqual(session._request(SCHEDULE_LIST), [])
        recovered.assert_called_once()
        with self.assertRaises(LoginExpired):
            session._request(SCHEDULE_LIST)

    def test_browser_projection_and_autofill_guards(self):
        from pathlib import Path
        from shutil import which
        import subprocess
        from threading import Event
        from unittest.mock import Mock
        from rpa_monitor.plan_browser_bridge import BrowserReadSession
        from rpa_monitor.plan_timeout import validate_plan
        from rpa_monitor.timeout_suggestions import _fingerprint
        from test_plan_timeout import fixture
        node = which("node")
        if not node:
            self.skipTest("Node.js required for isolated extension tests")
        plan = fixture()
        plan["remark"] = "模拟备注"
        uid = plan["scheduleUuid"] = "00000000-0000-0000-0000-000000000001"
        run = subprocess.run([node, str(Path(__file__).with_name("browser_reader.cjs"))],
            input=json.dumps(plan), encoding="utf-8", capture_output=True, timeout=12,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.assertEqual(run.returncode, 0, run.stderr)
        session = BrowserReadSession(Mock(), Event())
        session.bridge.exchange.return_value = {"code": "200", "success": True, "context": "doc",
                                                "data": json.loads(run.stdout)}
        reduced = session.read(uid)
        self.assertEqual(_fingerprint(reduced), _fingerprint(plan))
        self.assertNotIn("settings", reduced["robots"][0])
        self.assertNotIn("alarmConfigs", reduced)
        with self.assertRaises(PermissionError):
            validate_plan(reduced)

    def test_raw_record_identity_does_not_use_job_or_application_uuid(self):
        plan_id = "00000000-0000-4000-8000-000000000002"
        job = {"jobUuid": plan_id, "robotUuid": plan_id, "taskName": "常规任务"}
        row = {"raw": {"job": job}, "wrapped": True}
        self.assertEqual(record_plan(row), {"id": None, "name": "常规任务"})
        job["scheduleUuid"] = plan_id
        self.assertEqual(record_plan(row)["id"], plan_id)
        self.assertIsNone(record_plan({"raw": {"robotUuid": plan_id, "robotName": "高级应用"}}))

    def test_renewal_requires_click_bound_tab_pending_challenge_and_single_delivery(self):
        bridge = PlanBrowserBridge({"authOnly": True, "allowReadRenewal": True}, port=0)
        self.addCleanup(bridge.close)
        opener = build_opener(ProxyHandler({}))

        def post(path, body):
            request = Request(f"http://127.0.0.1:{bridge.server.server_port}/{path}",
                              data=json.dumps(body).encode(), headers={"Origin": EXTENSION_ORIGIN})
            try:
                with opener.open(request, timeout=3) as response:
                    return json.load(response)
            except HTTPError as exc:
                exc.close()
                return exc.code

        self.assertFalse(bridge.request_renewal())
        nonce = post("plan", {})["nonce"]
        handshake = post("result", {"tabId": 7, "nonce": nonce, "result": {"session": {"token": "test-a"}}})
        self.assertEqual(bridge.result()["session"]["token"], "test-a")
        pair = {"tabId": 7, "watch": handshake["watch"]}
        self.assertEqual(post("watch", pair), {"proof": nonce, "request": None})
        self.assertEqual(post("watch", {**pair, "tabId": 9}), 403)
        self.assertEqual(post("watch", {**pair, "watch": "wrong"}), 403)
        self.assertEqual(post("renew", pair), 409)
        self.assertTrue(bridge.request_renewal())
        challenge = post("watch", pair)["request"]
        self.assertTrue(challenge)
        update = {**pair, "nonce": challenge, "result": {"session": {"token": "test-b"}}}
        self.assertEqual(post("renew", {**update, "tabId": 8}), 403)
        self.assertEqual(post("renew", {**update, "nonce": nonce}), 409)
        self.assertTrue(post("renew", update)["ok"])
        self.assertEqual(post("renew", update), 409)
        self.assertEqual(bridge.result()["session"]["token"], "test-b")
        self.assertTrue(bridge.request_renewal())
        self.assertNotEqual(post("watch", pair)["request"], challenge)
        self.assertEqual(post("renew", update), 409)

    def test_old_extension_or_dashboard_connection_stays_one_shot(self):
        for flag, tab in ((False, 3), (True, None)):
            request = {"authOnly": True, "allowReadRenewal": flag}
            bridge = PlanBrowserBridge(request, port=0)
            self.addCleanup(bridge.close)
            code, reply = bridge._accept("/result", {"nonce": bridge.nonce, "tabId": tab,
                                        "result": {"session": {"token": "test"}}}, request)
            self.assertEqual((code, reply), (200, {"ok": True}))
            self.assertFalse(bridge.request_renewal())

    def test_only_authorized_origin_and_one_matching_response(self):
        bridge = PlanBrowserBridge({"id": None, "name": "常规任务"}, port=0)
        self.addCleanup(bridge.close)
        base = f"http://127.0.0.1:{bridge.server.server_port}"
        opener = build_opener(ProxyHandler({}))

        def post(path, body, origin=EXTENSION_ORIGIN):
            request = Request(base + path, data=json.dumps(body).encode(),
                              headers={"Origin": origin, "Content-Type": "application/json"})
            try:
                with opener.open(request, timeout=3) as response:
                    return json.load(response)
            except HTTPError as exc:
                exc.close()
                raise

        with self.assertRaises(HTTPError) as wrong_origin:
            post("/plan", {}, "https://wrong.example")
        self.assertEqual(wrong_origin.exception.code, 403)
        plan = post("/plan", {})
        self.assertEqual(plan["name"], "常规任务")
        with self.assertRaises(HTTPError) as wrong_nonce:
            post("/result", {"nonce": "wrong", "result": {}})
        self.assertEqual(wrong_nonce.exception.code, 400)
        body = {"nonce": plan["nonce"], "result": {"wait": "10 分钟", "apps": []}}
        self.assertTrue(post("/result", body)["ok"])
        self.assertEqual(bridge.result(), body["result"])
        with self.assertRaises(HTTPError) as replay:
            post("/result", body)
        self.assertEqual(replay.exception.code, 409)
