import copy
import unittest
from unittest.mock import Mock, patch

from rpa_monitor.plan_timeout import ConsoleSession, prepare, timeout_view


def fixture():
    return {"scheduleUuid": "test-plan", "name": "测试计划", "type": "period", "enabled": False,
            "clientScope": "specify", "executeScope": "any", "robotClientUuids": ["test-machine"],
            "robotClientGroup": {}, "alarmConfigs": [], "cronInterface": {"hour": 8},
            "enabledWaitTimeout": True,
            "waitTimeoutSettings": {"waitTimeoutDay": 0, "waitTimeoutHour": 0, "waitTimeoutMin": 10},
            "robots": [{"robotUuid": "test-app", "robotName": "测试应用", "enableRunTimeout": True,
                        "settings": {"inputs": [{"name": "测试参数", "value": "preserve"}]},
                        "runTimeoutSettings": {"runTimeoutDay": 0, "runTimeoutHour": 1, "runTimeoutMin": 0}},
                       {"robotUuid": "other", "enableRunTimeout": False}]}


class TimeoutTests(unittest.TestCase):
    def test_console_detail_uuid_flows_through_preview_submit_and_readback(self):
        session = ConsoleSession("test-only")
        detail = fixture()
        detail["uuid"] = detail.pop("scheduleUuid")
        detail["runTimes"] = 32
        detail["robotClients"] = [{"runtimeState": "display-only"}]
        del detail["robotClientGroup"]
        detail["waitTimeoutSettings"] = {"waitTimeoutMin": 10, "waitTimeout": 600}
        detail["robots"][0]["runTimeoutSettings"] = None
        response = copy.deepcopy(detail)
        response["waitTimeoutSettings"] = {"waitTimeoutMin": 30, "waitTimeout": 1800}
        response["robots"][0]["runTimeoutSettings"] = {"runTimeoutHour": 2}
        session._request = Mock(side_effect=[detail, detail, None, response])
        original = session.read("test-plan")
        proposed = prepare(original, 0, True, 30, True, 120)
        self.assertEqual(proposed["scheduleUuid"], "test-plan")
        self.assertNotIn("waitTimeout", proposed["waitTimeoutSettings"])
        self.assertEqual(timeout_view(session.save(original, proposed)), timeout_view(proposed))
        payload = session._request.call_args_list[2].kwargs["payload"]
        self.assertEqual(payload["scheduleType"], "period")
        self.assertEqual(payload["robotClients"], ["test-machine"])
        self.assertFalse(payload["enabled"])
        self.assertNotIn("runTimes", payload)
        self.assertEqual([c.args[0].rsplit("/", 1)[-1] for c in session._request.call_args_list],
                         ["detail", "detail", "schedule", "detail"])

    def test_read_rejects_wrong_and_conflicting_ids(self):
        session = ConsoleSession("test-only")
        for result in ({}, {"uuid": "wrong"}, {"uuid": "test-plan", "scheduleUuid": "wrong"}):
            session._request = Mock(return_value=result)
            with self.assertRaisesRegex(RuntimeError, "ID"):
                session.read("test-plan")

    def test_changes_only_selected_timeouts_preserving_disabled_plan(self):
        old = fixture(); snapshot = copy.deepcopy(old)
        new = prepare(old, 0, True, 30, True, 120)
        self.assertEqual(old, snapshot)
        self.assertFalse(new["enabled"])
        for key in old.keys() - {"enabledWaitTimeout", "waitTimeoutSettings", "robots"}:
            self.assertEqual(old[key], new[key])
        self.assertEqual(new["robots"][1], old["robots"][1])
        self.assertEqual(new["robots"][0]["settings"], old["robots"][0]["settings"])
        self.assertEqual(timeout_view(new)["wait"], [True, 30])
        self.assertEqual(timeout_view(new)["run"][0], ["test-app", True, 120])

    def test_fail_closed_missing_contract_invalid_limits(self):
        old = fixture(); del old["alarmConfigs"]
        with self.assertRaises(ValueError): prepare(old, 0, True, 30, True, 60)
        for value in (0, 15841, True):
            with self.assertRaises(ValueError): prepare(fixture(), 0, True, value, True, 60)

    def test_disabling_preserves_duration(self):
        old = fixture(); new = prepare(old, 0, False, 30, False, 60)
        self.assertEqual(old["waitTimeoutSettings"], new["waitTimeoutSettings"])
        self.assertEqual(old["robots"][0]["runTimeoutSettings"], new["robots"][0]["runTimeoutSettings"])

    def test_conflict_stops_before_write(self):
        session = ConsoleSession("test-only")
        old = fixture(); changed = fixture(); changed["cronInterface"]["hour"] = 9
        session.read = Mock(return_value=changed); session._request = Mock()
        with self.assertRaisesRegex(RuntimeError, "计划已变化"): session.save(old, old)
        session._request.assert_not_called()

    def test_save_single_submission_and_readback(self):
        session = ConsoleSession("test-only"); old = fixture()
        new = prepare(old, 0, True, 30, True, 120)
        session.read = Mock(side_effect=[old, new]); session._request = Mock(return_value=None)
        self.assertEqual(session.save(old, new), new)
        self.assertEqual(session._request.call_count, 1)

    def test_ambiguous_write_never_retries(self):
        session = ConsoleSession("test-only"); session.read = Mock(return_value=fixture())
        session._request = Mock(side_effect=RuntimeError("transport"))
        with self.assertRaisesRegex(RuntimeError, "禁止直接重复提交"): session.save(fixture(), fixture())
        self.assertEqual(session._request.call_count, 1)

    def test_readback_rejects_unexpected_machine_or_enabled_change(self):
        session = ConsoleSession("test-only"); old = fixture()
        new = prepare(old, 0, True, 30, True, 120)
        checked = copy.deepcopy(new); checked["enabled"] = True
        session.read = Mock(side_effect=[old, checked]); session._request = Mock(return_value=None)
        with self.assertRaisesRegex(RuntimeError, "其他计划配置"): session.save(old, new)

    def test_readback_failure_does_not_retry_submission(self):
        session = ConsoleSession("test-only"); old = fixture()
        session.read = Mock(side_effect=[old, RuntimeError("unavailable")])
        session._request = Mock(return_value=None)
        with self.assertRaisesRegex(RuntimeError, "回读失败"): session.save(old, old)
        self.assertEqual(session._request.call_count, 1)

    def test_cleared_token_blocks_requests(self):
        session = ConsoleSession("test-only"); session.clear()
        with self.assertRaises(ValueError): session.read("test-plan")

    def test_body_business_failure_is_sanitized(self):
        session = ConsoleSession("test-only")
        response = Mock(); response.status = 200
        response.read.return_value = b'{"success":false,"code":401,"msg":"do-not-show"}'
        session._opener.open = Mock()
        session._opener.open.return_value.__enter__ = Mock(return_value=response)
        session._opener.open.return_value.__exit__ = Mock(return_value=False)
        with self.assertRaises(RuntimeError) as ctx: session.read("test-plan")
        self.assertNotIn("do-not-show", str(ctx.exception))
