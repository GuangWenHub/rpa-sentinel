"""Isolated, offline tests. Every CLI invocation is intercepted."""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from rpa_monitor import feishu_urgent as urgent


def ok(data, identity="bot"):
    return {"ok": True, "identity": identity, "data": data}


class FeishuUrgentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.now = datetime(2026, 12, 18, 18, 0, 2, tzinfo=urgent._BEIJING)
        self.replies = [
            {"profile": "work", "appId": "test", "identity": "user",
             "available": True, "onBehalfOf": {"openId": "ou_me"}},
            {"verified": True, "identity": "user", "appId": "test",
             "identities": {"user": {"openId": "ou_me"}}},
            ok({"open_id": "ou_me", "union_id": "same-person", "tenant_key": "same"}, "user"),
            ok({"items": [{"open_id": "ou_me", "union_id": "same-person"}]}),
            ok({"message_id": "om_msg"}),
            ok({"invalid_user_id_list": []}),
            ok({}),
        ]
        self.run = self.replace(urgent.subprocess, "run", side_effect=self.mock_cli)
        self.replace(urgent, "_executable", return_value="lark-cli.exe")
        self.replace(urgent, "_now", side_effect=lambda: self.now)
        self.replace(urgent, "DATA_DIR", new=self.directory)

    def replace(self, obj, attr, **kwargs):
        stub = patch.object(obj, attr, **kwargs)
        self.addCleanup(stub.stop)
        return stub.start()

    def mock_cli(self, argv, **options):
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            reply = reply()
        return subprocess.CompletedProcess(argv, 0, json.dumps(reply), "sensitive")

    def send(self):
        return urgent.send_offline_urgent(["bot1", "bot1", " bot4 ", "机器人甲"], enabled=True)

    def test_opt_in_clock_and_empty_guards_precede_all_io(self):
        self.assertEqual(urgent.send_offline_urgent(["bot1"])["status"], "disabled")
        self.assertEqual(urgent.send_offline_urgent(["bot1"], enabled="false")["status"], "disabled")
        self.assertEqual(urgent.send_offline_urgent(["", " "], enabled=True)["status"], "empty")
        for h, m in [(17, 59), (18, 1), (19, 0)]:
            self.now = self.now.replace(hour=h, minute=m)
            self.assertEqual(self.send()["status"], "outside_window")
        self.run.assert_not_called()
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_merge_one_message_only_self_two_buzz_requests(self):
        result = self.send()
        self.assertEqual(result["status"], "accepted")
        self.assertEqual(self.run.call_count, 7)
        calls = self.run.call_args_list
        self.assertIn("--verify", calls[1].args[0])
        self.assertIn("/open-apis/contact/v3/users/batch", calls[3].args[0])
        self.assertNotIn("ou_me", str(calls[3].args[0]))
        self.assertEqual(json.loads(calls[3].kwargs["input"]),
                         {"user_ids": ["ou_me"], "user_id_type": "open_id"})
        for call in calls[1:]:
            self.assertEqual(call.args[0][1:3], ["--profile", "work"])
            self.assertFalse(call.kwargs["shell"])
        for call in calls[4:]:
            argv = call.args[0]
            self.assertEqual(argv[argv.index("--as") + 1], "bot")
            self.assertNotIn("--yes", argv)
            self.assertNotIn("--chat-id", argv)
        dm = calls[4].args[0]
        self.assertEqual(dm[dm.index("--user-id") + 1], "ou_me")
        self.assertEqual(dm[dm.index("--idempotency-key") + 1], "sentinel-robot-offline-2026-12-18")
        self.assertIn("bot1、bot4、机器人甲", calls[4].kwargs["input"])
        self.assertNotIn("bot1", str(dm))
        for channel, call in zip(["urgent_phone", "urgent_sms"], calls[5:]):
            argv = call.args[0]
            self.assertIn(channel, argv)
            self.assertEqual(argv[argv.index("--message-id") + 1], "om_msg")
            self.assertEqual(json.loads(call.kwargs["input"]), {"user_id_list": ["ou_me"]})
        self.assertEqual(self.send()["status"], "duplicate")
        self.assertEqual(self.run.call_count, 7)

    def test_same_day_race_and_next_day(self):
        self.replies *= 2
        with ThreadPoolExecutor(max_workers=4) as pool:
            statuses = list(pool.map(lambda _: self.send()["status"], range(4)))
        self.assertCountEqual(statuses, ["accepted", "duplicate", "duplicate", "duplicate"])
        self.now += timedelta(days=1)
        self.assertEqual(self.send()["status"], "accepted")
        self.assertEqual(self.run.call_count, 14)

    def test_unverified_user_blocked(self):
        self.replies[1]["verified"] = False
        self.assertEqual(self.send()["reason"], "identity_unverified")
        self.assertEqual(self.run.call_count, 2)

    def test_wrong_account_blocked(self):
        self.replies[2]["data"]["open_id"] = "ou_other"
        self.assertEqual(self.send()["status"], "failed")
        self.assertEqual(self.run.call_count, 3)

    def test_cross_tenant_contact_blocked(self):
        self.replies[3]["data"]["items"][0]["is_cross_tenant"] = True
        self.assertEqual(self.send()["reason"], "identity_unverified")
        self.assertEqual(self.run.call_count, 4)

    def test_missing_or_ambiguous_contact_blocked(self):
        self.replies[3]["data"]["items"] *= 2
        self.assertEqual(self.send()["reason"], "identity_unverified")
        self.assertEqual(self.run.call_count, 4)

    def test_different_union_id_blocked(self):
        self.replies[3]["data"]["items"][0]["union_id"] = "other"
        self.assertEqual(self.send()["reason"], "identity_unverified")
        self.assertEqual(self.run.call_count, 4)

    def test_unverified_tenant_blocked(self):
        self.replies[3]["data"]["items"][0]["tenant_key"] = "different"
        self.assertEqual(self.send()["reason"], "identity_unverified")
        self.assertEqual(self.run.call_count, 4)

    def test_wrong_bot_identity_blocked(self):
        self.replies[3]["identity"] = "user"
        self.assertEqual(self.send()["status"], "failed")
        self.assertEqual(self.run.call_count, 4)

    def test_storage_failure_prevents_io(self):
        self.replace(urgent, "_reserve", side_effect=OSError("private"))
        self.assertEqual(self.send()["reason"], "reservation_failed")
        self.run.assert_not_called()

    def test_timeout_never_resends_or_buzzes(self):
        self.replies[4] = subprocess.TimeoutExpired("confidential", 8)
        result = self.send()
        self.assertEqual(result["message"], "unknown")
        self.assertEqual(self.send()["status"], "duplicate")
        self.assertEqual(self.run.call_count, 5)
        self.assertNotIn("confidential", str(result))

    def test_invalid_message_id_blocks_both_channels(self):
        self.replies[4] = ok({"message_id": "bm_batch"})
        self.assertEqual(self.send()["status"], "unknown")
        self.assertEqual(self.run.call_count, 5)

    def test_no_scope_no_retry(self):
        self.replies[4] = {"ok": False, "error": "sensitive"}
        self.assertEqual(self.send()["message"], "failed")
        self.assertEqual(self.run.call_count, 5)

    def test_channels_independent(self):
        self.replies[5] = ok({"invalid_user_id_list": ["ou_me"]})
        result = self.send()
        self.assertEqual((result["status"], result["phone"], result["sms"]),
                         ("partial", "failed", "accepted"))

    def test_clock_rechecked_before_each_write(self):
        def late_phone():
            self.now += timedelta(minutes=1)
            return ok({})
        self.replies[5] = late_phone
        result = self.send()
        self.assertEqual((result["status"], result["phone"], result["sms"]),
                         ("partial", "accepted", "skipped"))
        self.assertEqual(self.run.call_count, 6)

    def test_no_credentials_or_business_data_in_receipt_or_database(self):
        result = urgent.send_offline_urgent(
            ["bot1", "access_key_secret", "cookie=example", "admin\n@everyone", "token"], enabled=True)
        msg = self.run.call_args_list[4].kwargs["input"]
        self.assertIn("bot1", msg)
        for hidden in ["secret", "cookie", "everyone", "token"]:
            self.assertNotIn(hidden, msg)
        saved = (self.directory / "feishu_urgent.sqlite3").read_bytes()
        for name in ["ou_me", "om_msg", "bot1", "sensitive", "secret"]:
            self.assertNotIn(name, str(result))
            self.assertNotIn(name.encode(), saved)
