"""Robot monitoring tests use only fixture pages, mocked notifications and temporary files."""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, call, patch

from rpa_monitor import robot_watch as rw, storage


def client(uid="a", state="idle", name="bot1"):
    return {"robotClientUuid": uid, "robotClientName": name, "status": state, "remark": "unrelated"}


def page(*rows, number=1, total=None, size=100):
    total = len(rows) if total is None else total
    return {"data": list(rows), "page": {"page": number, "total": total,
            "size": size, "pages": (total + size - 1) // size}}


class RobotWatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / rw.FILE
        self.start(patch.object(storage, "DATA_DIR", self.root))
        self.start(patch.object(rw.config, "ENV_FILE", self.root / ".env"))
        self.start(patch.object(storage, "ensure_layout"))
        self.api = self.start(patch.object(rw, "YingdaoClient"))
        self.request = self.api.return_value._post
        self.request.return_value = page(client())
        self.toast = Mock()
        self.urgent = self.start(patch("rpa_monitor.feishu_urgent.send_offline_urgent"))
        self.urgent.return_value = {"status": "accepted", "phone": "accepted", "sms": "accepted"}
        self.now = self.start(patch.object(rw, "_now"))
        self.now.return_value = datetime(2026, 12, 18, 16, 50, tzinfo=rw.BEIJING)
        self.watch = rw.RobotWatch(self.toast)

    def start(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def enable(self, **flags):
        self.watch.snapshot(refresh=True)
        self.watch.configure({"enabled": True, "windows": True, "urgent": True,
                              "robots": [{"id": "a", **flags}]})
        self.watch.tick()

    def test_disabled_never_sends_or_polls_but_explicit_refresh_lists_clients(self):
        self.watch.tick()
        self.assertFalse(self.watch.snapshot()["enabled"])
        self.api.assert_not_called()
        self.assertFalse(self.path.exists())
        self.now.return_value = self.now.return_value.replace(hour=18, minute=0)
        self.request.return_value = page(client(state="offline"))
        result = self.watch.snapshot(refresh=True)
        self.request.assert_called_once_with("/oapi/dispatch/v2/client/list", {"page": 1, "size": 100})
        self.assertFalse(result["robots"][0]["online"])
        self.assertFalse(any(result[k] for k in rw.GLOBAL))
        self.assertNotIn("unrelated", self.path.read_text("utf-8"))
        self.watch.configure({"windows": True, "urgent": True, "robots": [{"id": "a", "evening": True}]})
        self.watch.tick()
        self.assertEqual(self.request.call_count, 1)
        self.toast.assert_not_called()
        self.urgent.assert_not_called()

    def test_running_is_online_and_only_real_transitions_alert(self):
        self.enable(watch=True, up=True, down=True)
        for status, count in [("running", 0), ("offline", 1), ("offline", 1),
                              ("running", 2), ("idle", 2)]:
            self.request.return_value = page(client(state=status))
            self.watch.tick()
            row = self.watch.snapshot()["robots"][0]
            self.assertEqual((row["status"], row["online"]), (status, status != "offline"))
            self.assertEqual(self.toast.call_count, count)
        self.assertIn("已掉线", str(self.toast.call_args_list[0]))
        self.assertIn("已上线", str(self.toast.call_args_list[1]))
        self.request.side_effect = rw.OpenAPIError(None, transient=True, timed_out=True)
        result = self.watch.snapshot(refresh=True)
        self.assertIn("请求超时", result["error"])
        self.assertIsNone(result["robots"][0]["online"])
        self.assertEqual(self.toast.call_count, 2)

    def test_new_credentials_replace_cached_client(self):
        env = self.root / "fixture.env"
        with patch.object(rw.config, "ENV_FILE", env):
            self.watch.snapshot(refresh=True)
            self.watch.snapshot(refresh=True)
            self.assertEqual(self.api.call_count, 1)
            env.write_text("fixture only", encoding="utf-8")
            self.watch.snapshot(refresh=True)
            self.assertEqual(self.api.call_count, 2)

    def test_stale_window_cannot_turn_monitor_back_on(self):
        self.enable(evening=True)
        old = self.watch.snapshot()
        self.watch.configure({"enabled": False, "revision": old["revision"]})
        with self.assertRaisesRegex(ValueError, "其他窗口"):
            self.watch.configure(old)
        self.assertFalse(self.watch.snapshot()["enabled"])

    def test_pages_verified_and_data_bound_to_uuid_not_name_or_order(self):
        self.request.side_effect = [
            page(client(), total=2, size=1),
            page(client("b", "offline", "bot2"), total=2, size=1, number=2),
        ]
        rows = self.watch.snapshot(refresh=True)["robots"]
        self.assertEqual([r["online"] for r in rows], [True, False])
        self.assertEqual(self.request.call_args_list[1], call(rw.CLIENTS, {"page": 2, "size": 100}))
        self.request.side_effect = None
        self.watch.configure({"robots": [{"id": "b", "watch": True}]})
        self.request.return_value = page(client("b", name="renamed"), client())
        before, after = rw.RobotWatch(self.toast).snapshot(True)["robots"]
        self.assertEqual((before["name"], before["watch"], after["watch"]), ("renamed", True, False))

    def test_missing_pages_duplicate_uuid_and_unknown_status_do_not_alarm(self):
        self.enable(watch=True, up=True, down=True, evening=True)
        self.now.return_value = self.now.return_value.replace(hour=18, minute=0)
        for reply in [page(client(state="offline"), total=2),
                      page(client(), client(state="offline")), {"data": []},
                      page(client(state="new-state")), page()]:
            self.request.return_value = reply
            self.watch.tick()
            self.assertIsNone(self.watch.snapshot()["robots"][0]["online"])
        self.now.return_value += timedelta(minutes=1)
        self.request.return_value = page(client(state="offline"))
        self.watch.tick()
        self.toast.assert_not_called()
        self.urgent.assert_not_called()

    def test_daily_change_once_recovery_and_reconnect(self):
        self.enable(watch=True, up=True, down=True)
        self.request.return_value = page(client(state="offline"))
        self.watch.snapshot(refresh=True)
        self.toast.assert_not_called()
        self.watch.tick()
        rw.RobotWatch(self.toast).tick()
        self.assertEqual(self.toast.call_count, 1)
        self.assertIn("bot1 已掉线", self.toast.call_args.args[1])
        self.request.return_value = page(client())
        self.watch.tick()
        self.assertIn("bot1 已上线", self.toast.call_args.args[1])
        self.request.side_effect = RuntimeError("private payload")
        self.watch.tick()
        self.assertTrue(self.watch.snapshot()["error"])
        self.assertNotIn("private payload", self.path.read_text("utf-8"))
        self.request.side_effect = None
        self.request.return_value = page(client(state="offline"))
        self.watch.tick()
        self.assertEqual(self.toast.call_count, 2)
        self.urgent.assert_not_called()

    def test_all_seven_slots_combined_only_escalate_once_even_after_restart(self):
        self.request.return_value = page(client(state="offline"), client("b", "offline", "bot2"))
        self.enable(evening=True)
        self.watch.configure({"robots": [{"id": "b", "evening": True}]})
        for _ in range(8):
            self.now.return_value += timedelta(minutes=10)
            self.watch.tick()
            rw.RobotWatch(self.toast).tick()
        self.assertEqual(self.request.call_count, 8)  # one manual refresh, seven scheduled observations
        self.assertEqual(self.toast.call_count, 7)
        self.assertTrue(all("bot1、bot2" in args.args[1] for args in self.toast.call_args_list))
        self.urgent.assert_called_once_with(["bot1", "bot2"], enabled=True)
        self.assertIn("电话已受理，短信已受理", self.watch.snapshot()["events"][0]["message"])

    def test_restart_restores_readback_notifications_and_both_monitor_lists(self):
        self.enable(watch=True, up=True, down=True, evening=True)
        self.now.return_value = self.now.return_value.replace(hour=18, minute=0)
        self.request.return_value = page(client(state="offline"))
        self.watch.tick()
        expected = self.watch.snapshot()
        self.assertFalse(expected["robots"][0]["online"])
        self.assertTrue(all(expected[key] for key in rw.GLOBAL))
        self.assertTrue(all(expected["robots"][0][key] for key in rw.FLAGS))
        self.assertIn("已掉线", expected["events"][0]["message"])
        self.assertIn("电话已受理", expected["events"][0]["message"])
        self.assertEqual(expected["updatedAt"], "2026-12-18 18:00:00")
        self.request.reset_mock()
        restored = rw.RobotWatch(self.toast)
        self.assertEqual(restored.snapshot(), expected)
        self.request.assert_not_called()
        restored.tick()
        self.toast.assert_called_once()
        self.urgent.assert_called_once()
        self.request.return_value = page(client())
        self.now.return_value += timedelta(minutes=1)
        restored.tick()
        events = rw.RobotWatch(self.toast).snapshot()["events"]
        self.assertIn("已上线", events[0]["message"])
        self.assertEqual(events[1:], expected["events"])
        self.urgent.assert_called_once()
        updated = restored.configure({"enabled": False, "revision": expected["revision"]})
        self.assertEqual(rw.RobotWatch(self.toast).snapshot(), updated)
        self.request.reset_mock()
        rw.RobotWatch(self.toast).tick()
        self.request.assert_not_called()

    def test_invalid_transition_or_event_never_overwrites_file_or_dispatches_after_restart(self):
        self.enable(watch=True, up=True, down=True, evening=True)
        self.now.return_value = self.now.return_value.replace(hour=18, minute=0)
        self.request.return_value = page(client(state="offline"))
        self.request.reset_mock()
        saved = json.loads(self.path.read_text("utf-8"))
        for invalid in ({"error": None}, {"slot": "corrupt"}, {"seen": {"a": "false"}},
                        {"robots": saved["robots"] * 2}, {"events": [{}]}, {"updatedAt": []}):
            self.path.write_text(json.dumps({**saved, **invalid}), encoding="utf-8")
            original = self.path.read_bytes()
            restored = rw.RobotWatch(self.toast)
            self.assertTrue(restored.snapshot()["error"])
            self.assertFalse(restored.snapshot()["enabled"])
            restored.tick()
            self.assertEqual(original, self.path.read_bytes())
        self.request.assert_not_called()
        self.toast.assert_not_called()
        self.urgent.assert_not_called()

    def test_no_catchup_or_calls_for_eligible_robot_that_came_back(self):
        self.request.return_value = page(client(state="offline"))
        self.enable(evening=True)
        self.now.return_value = self.now.return_value.replace(hour=17, minute=1)
        self.watch.tick()
        self.now.return_value = self.now.return_value.replace(hour=18, minute=0)
        self.request.return_value = page(client())
        self.watch.tick()
        self.now.return_value += timedelta(minutes=1)
        self.request.return_value = page(client(state="offline"))
        self.watch.tick()
        self.urgent.assert_not_called()
        self.toast.assert_not_called()

    def test_disabling_while_reading_prevents_stale_dispatch(self):
        self.enable(evening=True)
        self.now.return_value = self.now.return_value.replace(hour=18, minute=0)

        def disable(*args):
            self.watch.configure({"enabled": False})
            return page(client(state="offline"))

        self.request.side_effect = disable
        self.watch.tick()
        self.assertFalse(self.watch.snapshot()["enabled"])
        self.toast.assert_not_called()
        self.urgent.assert_not_called()

    def test_channel_failures_visible_without_leaking_errors_or_resending(self):
        self.enable(evening=True)
        self.toast.side_effect = RuntimeError("private payload")
        self.urgent.return_value = {"status": "partial", "phone": "accepted", "sms": "failed",
                                    "reason": "private payload"}
        self.request.return_value = page(client(state="offline"))
        self.now.return_value = self.now.return_value.replace(hour=18, minute=0)
        self.watch.tick()
        self.watch.tick()
        self.urgent.assert_called_once()
        self.toast.assert_called_once()
        message = self.watch.snapshot()["events"][0]["message"]
        self.assertIn("电话已受理，短信失败", message)
        self.assertIn("Windows 通知提交失败", message)
        self.assertNotIn("private payload", message)

    def test_bad_config_write_failure_and_explicit_channel_opt_in(self):
        self.enable(evening=True)
        for bad in [{"enabled": 1}, {"urgent": "true"}, {"robots": [{"id": "unknown"}]},
                    {"robots": [{"id": "a", "evening": "yes"}]}]:
            with self.assertRaises(ValueError):
                self.watch.configure(bad)
        self.now.return_value = self.now.return_value.replace(hour=18, minute=0)
        self.request.return_value = page(client(state="offline"))
        with patch.object(storage, "write_json", side_effect=OSError()):
            self.watch.tick()
        self.assertTrue(self.watch.snapshot()["error"])
        self.watch.configure({"windows": False, "urgent": False})
        self.watch.tick()
        self.assertIn("下班未上线", self.watch.snapshot()["events"][0]["message"])
        self.toast.assert_not_called()
        self.urgent.assert_not_called()
        self.path.write_text("{broken", encoding="utf-8")
        self.watch.tick()
        self.assertFalse(self.watch.snapshot()["enabled"])
        self.assertEqual(self.path.read_text("utf-8"), "{broken")

    def test_native_notification_result_and_timeout_are_distinct(self):
        self.enable(watch=True, up=True, down=True)
        self.request.return_value = page(client(state="offline"))
        self.watch.tick()
        self.assertIn("Windows 通知已提交", self.watch.snapshot()["events"][0]["message"])
        self.toast.side_effect = TimeoutError("private")
        self.request.return_value = page(client())
        self.watch.tick()
        event = self.watch.snapshot()["events"][0]["message"]
        self.assertIn("响应超时", event)
        self.assertNotIn("private", event)
        self.assertNotIn("权限", event)
        self.request.return_value = page(client(state="offline"))
        rw.RobotWatch().tick()
        self.assertIn("未连接哨兵托盘", self.watch.snapshot()["events"][0]["message"])


if __name__ == "__main__":
    unittest.main()
