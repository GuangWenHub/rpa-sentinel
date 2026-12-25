"""Offline Windows tray tests. The shell, notifications and all business calls stay isolated."""
import ctypes
from datetime import datetime
import uuid
import os
from pathlib import Path
import queue
import subprocess
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from app import web_console as host


@unittest.skipUnless(os.name == "nt", "Windows browser launch")
class LaunchTests(unittest.TestCase):
    def test_linked_worktree_stops_before_credentials_and_scheduler(self):
        with TemporaryDirectory() as folder, patch.object(host, "ROOT", Path(folder)), \
                patch.object(host, "_message") as message, patch.object(host, "Instance") as instance:
            (Path(folder) / ".git").write_text("gitdir: synthetic", encoding="utf-8")
            self.assertEqual(host.main(), 1)
            instance.assert_not_called()
            message.assert_called_once()
            self.assertFalse((Path(folder) / ".env").exists())
            (Path(folder) / ".env").touch()
            self.assertEqual(host.main(), 1)
            instance.assert_not_called()

    def test_child_breaks_away_and_only_receives_address_on_stdin(self):
        address = "http://127.0.0.1:1234/#sentinel=example"
        with patch.object(host.subprocess, "run", return_value=Mock(returncode=0)) as run:
            self.assertTrue(host._launch_browser(address))
            args, options = run.call_args
            # The interpreter may itself reside under a folder named rpa-sentinel.
            self.assertEqual(args[0][0], host.sys.executable)
            self.assertNotIn("sentinel", str(args[0][1:]))
            self.assertNotIn(address, str(args))
            self.assertNotIn("example", str(args[0][1:]))
            self.assertEqual(options["input"], address.encode("ascii"))
            for flag in (subprocess.CREATE_NO_WINDOW, subprocess.CREATE_BREAKAWAY_FROM_JOB):
                self.assertTrue(options["creationflags"] & flag)
            run.return_value.returncode = 1
            self.assertFalse(host._launch_browser(address))
            run.side_effect = subprocess.TimeoutExpired("mock", 10)
            self.assertFalse(host._launch_browser(address))
            run.side_effect = OSError("mock")
            self.assertFalse(host._launch_browser(address))

    def test_activation_only_signals_an_existing_instance(self):
        with patch.object(host, "_kernel") as create:
            kernel = create.return_value
            kernel.OpenEventW.return_value = 0
            self.assertFalse(host.activate_existing())
            kernel.SetEvent.assert_not_called()
            kernel.OpenEventW.return_value = 321
            self.assertTrue(host.activate_existing())
            kernel.SetEvent.assert_called_once_with(321)
            kernel.CloseHandle.assert_called_once_with(321)


    def test_exclusive_lock_and_original_activation_event(self):
        with TemporaryDirectory() as folder, patch.object(host, "DATA_DIR", Path(folder)), \
                patch.object(host, "_EVENT", "Local\\SentinelTest" + uuid.uuid4().hex):
            owner, other = host.Instance(), host.Instance()
            try:
                self.assertTrue(owner.acquire())
                self.assertFalse(other.acquire())
                self.assertTrue(owner.activated())
                self.assertFalse(owner.activated())
                # An old desktop host can have the file locked without an event.
                with patch.object(host, "activate_existing", return_value=False), patch.object(host.time, "sleep"):
                    with self.assertRaises(OSError):
                        other.acquire()
            finally:
                owner.close()
                other.close()
            self.assertFalse((Path(folder) / "qt_console.lock").exists())
            try:
                self.assertTrue(other.acquire())
            finally:
                other.close()

    def test_hidden_window_dispatch_icon_and_destruction_with_shell_mocked(self):
        client = Mock(tray_target="selected")
        tray = host.WindowsTray(client)
        events = []

        def capture(command, pointer):
            value = ctypes.cast(pointer, ctypes.POINTER(host._NotifyData)).contents
            events.append((command, value.title, value.info, bool(value.icon)))
            return True

        tray.notify = capture  # No real registration or Windows notification.
        client.tick.side_effect = tray.quit

        def exercise():
            tray.show_message("测试任务", "记录缺失")
            post = tray.user.PostMessageW
            post(tray.hwnd, host._TRAY_MESSAGE, 1, host._BALLOON_CLICK)
            post(tray.hwnd, host._TRAY_MESSAGE, 1, host._DOUBLE_CLICK)
            post(tray.hwnd, tray.recreated, 0, 0)
            post(tray.hwnd, host._WM_TIMER, 1, 0)

        client.start.side_effect = exercise
        with patch.object(host, "_message") as popup, patch.object(host, "record_diagnostic"):
            self.assertEqual(tray.run(), 0)
            popup.assert_not_called()
        self.assertEqual([args.args for args in client.open_url.call_args_list], [("selected",), ()])
        self.assertEqual([event[0] for event in events], [0, 1, 0, 2])
        self.assertTrue(events[0][-1])
        self.assertEqual(events[1][1:3], ("测试任务", "记录缺失"))
        self.assertEqual(host._utf16("报表🚩", 3), "报表")


class WebConsoleTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        page = root / "web/dist/live/index.html"
        page.parent.mkdir(parents=True)
        page.write_bytes(b"connect-src 'none'")
        self.service = Mock(closing=threading.Event(), wake=threading.Event(), job="",
                            dispatched=threading.Lock(), lock=threading.RLock())
        self.service.busy.return_value = False
        self.watch = Mock()
        self.addresses = queue.Queue()
        self.waiter = Mock()
        self.messages = Mock()
        self.tray = Mock()
        self.instance = Mock()
        self.instance.activated.return_value = False
        self.started = threading.Event()
        self.watch.tick.side_effect = self.started.set
        for guard in (
            patch.object(host, "ROOT", root), patch.object(host, "DATA_DIR", root),
            patch.object(host, "WindowsTray", return_value=self.tray),
            patch.object(host, "_message", self.messages),
            patch.object(host, "Service", return_value=self.service),
            patch.object(host, "RobotWatch", return_value=self.watch),
            patch.object(host, "WebRecords"), patch.object(host, "WebActions"), patch.object(host, "WebSettings"),
            patch.object(host, "start_restart_waiter", self.waiter),
            patch.object(host, "_launch_browser", side_effect=lambda url: self.addresses.put(url) or True),
        ):
            guard.start()
            self.addCleanup(guard.stop)
        self.host = host.WebConsole(self.instance)
        self.addCleanup(self.cleanup_host)

    def cleanup_host(self):
        self.service.closing.set()
        self.host.server.changed.set()
        if self.host.threads:
            self.host.server.shutdown()
        self.host.server.server_close()
        for thread in self.host.threads:
            thread.join(2)
            self.assertFalse(thread.is_alive())

    def test_single_worker_group_and_graceful_exit_from_message_loop(self):
        def shell_loop():
            self.host.start()
            self.assertTrue(self.started.wait(2))
            self.assertTrue(self.addresses.get(timeout=2).startswith(self.host.server.origin))
            self.host.threads[2].join(2)
            self.host.threads[3].join(2)
            self.service.patrol.assert_called_once()
            self.service.dispatch.assert_called_once()
            self.host.command(6)
            return 0

        self.tray.run.side_effect = shell_loop
        self.assertEqual(self.host.run(), 0)
        self.tray.quit.assert_called_once()
        self.service.shutdown.assert_called_once()
        self.assertTrue(self.service.closing.is_set())

    def test_tray_uses_unique_tickets_and_discards_invalid_deep_links(self):
        for uid in ("", "job-1", "bad&job=job-2", "字" * 100, "x" * 129):
            self.host.open_url(uid)
            url = self.addresses.get(timeout=2)
            self.assertNotIn(self.host.server.key, url)
            prefix = self.host.server.origin + "/#sentinel="
            self.assertTrue(url.startswith(prefix))
            ticket = url[len(prefix):len(prefix) + 43]
            self.assertEqual(url, prefix + ticket + ("&job=job-1" if uid == "job-1" else ""))
            self.assertTrue(self.host.server.redeem(ticket))
        self.host.command(3)
        self.assertTrue(self.addresses.get(timeout=2).endswith("&page=plans"))
        self.service.status.return_value = {"paused": False}
        self.host.command(2)
        self.service.handle.assert_called_once_with("pause", {"paused": True})
        self.instance.activated.return_value = True
        self.host.tick()
        self.assertTrue(self.addresses.get(timeout=2).startswith(self.host.server.origin))

    def test_robot_monitor_write_blocks_exit_until_the_tick_finishes(self):
        self.host.start()
        self.assertTrue(self.started.wait(2))
        entered, release = threading.Event(), threading.Event()

        def tick():
            entered.set()
            release.wait(3)

        self.watch.tick.side_effect = tick
        self.host.server.changed.set()
        try:
            self.assertTrue(entered.wait(2))
            self.host.command(5)
            self.waiter.assert_not_called()
            self.assertFalse(self.service.closing.is_set())
            self.messages.assert_called_once()
        finally:
            release.set()

    def test_exit_atomic_against_scan_http_and_dispatch_and_idempotent_restart(self):
        self.service.busy.return_value = True
        self.host.exit()
        self.service.busy.return_value = False
        with self.host.server.activity() as active:
            self.assertTrue(active)
            self.host.command(5)
        with self.service.dispatched:
            self.host.command(5)
        self.waiter.assert_not_called()
        self.tray.quit.assert_not_called()
        self.waiter.side_effect = OSError("mock")
        self.host.command(5)
        self.assertIn("重启等待", self.messages.call_args.args[0])
        self.assertFalse(self.service.closing.is_set())
        self.waiter.reset_mock(side_effect=True)

        def starting():
            self.assertTrue(self.service.dispatched.locked())
            self.assertTrue(self.host.server.idle.locked())
            self.assertFalse(self.service.closing.is_set())

        self.waiter.side_effect = starting
        self.host.command(5)
        self.host.command(5)
        self.host.exit()
        self.waiter.assert_called_once()
        self.tray.quit.assert_called_once()
        self.assertTrue(self.service.closing.is_set())
        self.assertTrue(self.service.wake.is_set())
        with self.host.server.activity() as accepted:
            self.assertFalse(accepted)

    def test_robot_notification_is_paced_uses_native_receipt_and_own_target(self):
        receipt = host.Future()
        self.host.tray_target = "old"
        self.host.next_alert = float("inf")
        self.host.commands.put(("robot", (receipt, "机器人提醒", "bot1 已掉线")))
        self.host.tick()
        self.assertFalse(receipt.done())
        self.tray.show_message.assert_not_called()
        self.host.next_alert = 0
        self.tray.installed = False
        self.host.tick()
        self.assertFalse(receipt.done())
        self.tray.installed = True
        self.host.tick()
        self.assertIsNone(receipt.result(timeout=0))
        self.tray.show_message.assert_called_once_with("机器人提醒", "bot1 已掉线")
        self.host.open_url(self.host.tray_target)
        self.assertTrue(self.addresses.get(timeout=2).endswith("&page=robots"))
        self.assertFalse(self.host.tray_events)

    def test_robot_failure_timeout_and_no_late_replay(self):
        self.tray.show_message.side_effect = OSError("mock")
        receipt = host.Future()
        self.host.commands.put(("robot", (receipt, "机器人提醒", "bot1 已上线")))
        self.host.tick()
        with self.assertRaises(OSError):
            receipt.result(timeout=0)
        with patch.object(host.Future, "result", side_effect=TimeoutError()):
            with self.assertRaises(TimeoutError):
                self.host.notify_robot("机器人提醒", "bot1 已掉线")
        self.host.tick()
        self.tray.show_message.assert_called_once()
        self.assertIsNone(self.host.robot_notice)

    def test_alerts_feed_tray_and_web_and_coalesce_followups(self):
        rows = {"id": {"task": "模拟任务", "when": datetime.now(), "summary": "模拟超时"}}
        notices = [{"type": "new_error", "jobUuid": "id"}]
        with patch.object(host, "_scan_tray_rows", return_value=rows):
            result = self.host.deliver(notices)
            self.host.deliver(notices)
            self.host.tick()
            self.tray.show_message.assert_called_once()
            title, body = self.tray.show_message.call_args.args
            self.assertEqual((result[0]["name"], result[0]["text"]), (title, body))
            self.assertIn("模拟超时", body)
            self.assertEqual(self.host.tray_target, "id")
            self.host.next_alert = 0
            self.host.deliver([{"type": "ai_failed", "jobUuid": "id"}])
            self.host.tick()
            self.assertIn("AI 分析失败", self.tray.show_message.call_args.args[1])

    def test_backfill_is_paced_and_skips_already_handled_or_expired(self):
        rows = {str(n): {"when": datetime(2026, 12, n+1)} for n in range(25)}
        notices = [{"jobUuid": str(n), "title": f"任务{n}", "type": "new_error"} for n in range(25)]
        with patch.object(host, "_scan_tray_rows", return_value=rows):
            self.host.deliver(notices)
            self.host.deliver(notices)
            self.host.tick()
            self.assertEqual(self.host.tray_target, "24")
            self.assertEqual(len(self.host.tray_queue), 2)
            del rows["23"]
            self.host.next_alert = 0
            self.host.tick()
            self.assertEqual(self.host.tray_target, "22")
            self.assertEqual(self.tray.show_message.call_count, 2)
            self.assertIn("另有 22 条", self.tray.show_message.call_args.args[1])
            self.host.deliver([{"title": "同步提醒", "type": "other", "message": "连接未恢复"}])
            self.host.tick()
            self.host.tray_queue[0]["expires"] = 0
            self.host.next_alert = 0
            self.host.tick()
            self.assertEqual(self.tray.show_message.call_count, 2)

    def test_history_keeps_latest_hundred_even_when_toasts_are_capped(self):
        notices = [{"type": "new_error", "jobUuid": str(i), "title": str(i)} for i in range(110)]
        with patch.object(host, "_scan_tray_rows", return_value=None):
            events = self.host.deliver(notices)
        self.assertEqual(len(events), 100)
        self.assertEqual(set(events[0]), {"id", "name", "text", "at"})

    def test_failed_delivery_does_not_consume_the_alert(self):
        self.tray.show_message.side_effect = [OSError("mock"), None]
        notices = [{"type": "new_error", "jobUuid": "one"}]
        with patch.object(host, "record_diagnostic") as report:
            self.host.deliver(notices)
            self.host.tick()
            report.assert_called_once()
            self.host.deliver(notices)
            self.host.tick()
            self.assertEqual(self.tray.show_message.call_count, 2)
