"""Real offscreen Qt and ephemeral HTTP transport; no desktop or business side effects."""
from datetime import datetime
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
    def test_child_breaks_away_and_only_receives_address_on_stdin(self):
        address = "http://127.0.0.1:1234/#sentinel=example"
        with patch.object(host.subprocess, "run", return_value=Mock(returncode=0)) as run:
            self.assertTrue(host._launch_browser(address))
            args, options = run.call_args
            self.assertNotIn("sentinel", str(args))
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


class WebConsoleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = host.QApplication.instance() or host.QApplication([])

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        page = root / "web/dist/live/index.html"
        page.parent.mkdir(parents=True)
        page.write_bytes(b"connect-src 'none'")
        self.service = Mock(closing=threading.Event(), wake=threading.Event(), job="",
                            dispatched=threading.Lock(), lock=threading.RLock())
        self.watch = Mock()
        self.addresses = queue.Queue()
        self.waiter = Mock()
        self.messages = Mock()
        self.quit = Mock()
        self.started = threading.Event()
        self.watch.tick.side_effect = self.started.set
        for guard in (
            patch.object(host.qt, "ROOT", root),
            patch.object(host, "_kernel", return_value=Mock(CreateEventW=Mock(return_value=0))),
            patch.object(host, "QSystemTrayIcon", side_effect=lambda *args: Mock()),
            patch.object(host, "QMessageBox", self.messages),
            patch.object(host, "QApplication", quit=self.quit),
            patch.object(host, "Service", return_value=self.service),
            patch.object(host, "RobotWatch", return_value=self.watch),
            patch.object(host, "WebRecords"), patch.object(host, "WebActions"), patch.object(host, "WebSettings"),
            patch.object(host.qt, "start_restart_waiter", self.waiter),
            patch.object(host, "_launch_browser", side_effect=lambda url: self.addresses.put(url) or True),
            patch.object(host, "QDesktopServices",
                         openUrl=lambda url: self.addresses.put(url.toString()) or True),
            patch.object(host.NativeTools, "run_cli"),
            patch("rpa_monitor.timeout_replay.saved_replay_review", return_value=""),
            patch("app.plan_timeout_page.read_review", return_value={}),
        ):
            guard.start()
            self.addCleanup(guard.stop)
        self.host = host.WebConsole()
        self.addCleanup(self.cleanup_host)
        self.assertTrue(self.started.wait(2))

    def cleanup_host(self):
        self.service.closing.set()
        self.host.server.changed.set()
        self.host.server.shutdown()
        self.host.server.server_close()
        for thread in self.host.threads:
            thread.join(2)
            self.assertFalse(thread.is_alive())
        if self.host.native:
            self.host.native.hide()
            self.host.native.deleteLater()
        self.host.menu.deleteLater()
        self.host.deleteLater()
        self.app.processEvents()

    def test_tray_uses_unique_tickets_and_discards_invalid_deep_links(self):
        self.host.tray.show.assert_called_once()
        self.service.patrol.assert_called_once()
        self.service.dispatch.assert_called_once()
        self.assertIsNone(self.host.native)
        for uid in ("", "job-1", "bad&job=job-2", "字" * 100, "x" * 129):
            self.host.open_url(uid)
            url = self.addresses.get(timeout=2)
            self.assertNotIn(self.host.server.key, url)
            prefix = self.host.server.origin + "/#sentinel="
            self.assertTrue(url.startswith(prefix))
            ticket = url[len(prefix):len(prefix) + 43]
            self.assertEqual(url, prefix + ticket + ("&job=job-1" if uid == "job-1" else ""))
            self.assertTrue(self.host.server.redeem(ticket))

    def test_single_tray_and_scheduler_across_advanced_tool_navigation(self):
        self.host.open_tool("plans")
        tools = self.host.native
        self.assertIs(tools.pages.currentWidget(), tools.timeout_page)
        self.assertIsNot(tools.tray, self.host.tray)
        tools.tray.show.assert_not_called()
        self.assertFalse(tools.scheduler.isActive())
        for button in (tools.exit_button, tools.scan_button, tools.pause_button,
                       tools.save_button, tools.restart_button):
            self.assertTrue(button.isHidden())
        for key, index in (("stats", 2), ("monitor", 0), ("settings", 1), ("plans", 4)):
            self.host.open_tool(key)
            self.assertIs(self.host.native, tools)
            self.assertEqual(tools.pages.currentIndex(), index)
        tools.close()
        self.assertFalse(tools.isVisible())
        self.assertFalse(self.service.closing.is_set())
        for prop in ("writing", "busy"):
            setattr(tools.timeout_page, prop, True)
            self.host.restart()
            setattr(tools.timeout_page, prop, False)
        tools.workers.add("simulated")
        self.host.exit()
        tools.workers.clear()
        self.assertFalse(self.service.closing.is_set())
        self.waiter.assert_not_called()
        self.host.exit()
        self.quit.assert_called_once()

    def test_robot_monitor_write_blocks_exit_until_the_tick_finishes(self):
        entered, release = threading.Event(), threading.Event()

        def tick():
            entered.set()
            release.wait(3)

        self.watch.tick.side_effect = tick
        self.host.server.changed.set()
        try:
            self.assertTrue(entered.wait(2))
            self.host.restart()
            self.waiter.assert_not_called()
            self.assertFalse(self.service.closing.is_set())
            self.messages.information.assert_called_once()
        finally:
            release.set()

    def test_exit_atomic_against_scan_http_and_dispatch_and_idempotent_restart(self):
        self.service.job = "scheduled"
        self.host.exit()
        self.service.job = ""
        with self.host.server.activity() as active:
            self.assertTrue(active)
            self.host.restart()
        with self.service.dispatched:
            self.host.restart()
        self.waiter.assert_not_called()
        self.quit.assert_not_called()
        self.waiter.side_effect = OSError("mock")
        self.host.restart()
        self.messages.warning.assert_called_once()
        self.assertFalse(self.service.closing.is_set())
        self.waiter.reset_mock(side_effect=True)

        def starting():
            self.assertTrue(self.service.dispatched.locked())
            self.assertTrue(self.host.server.idle.locked())
            self.assertFalse(self.service.closing.is_set())

        self.waiter.side_effect = starting
        self.host.restart()
        self.host.restart()
        self.host.exit()
        self.waiter.assert_called_once()
        self.quit.assert_called_once()
        self.assertTrue(self.service.closing.is_set())
        self.assertTrue(self.service.wake.is_set())
        with self.host.server.activity() as accepted:
            self.assertFalse(accepted)

    def test_alerts_feed_tray_and_web_from_the_same_summary(self):
        rows = {"id": {"task": "模拟任务", "when": datetime.now(), "summary": "模拟超时"}}
        notices = [{"type": "new_error", "jobUuid": "id"}]
        with patch.object(host.qt, "_scan_tray_rows", return_value=rows):
            result = self.host.deliver(notices)
        self.host.tray.showMessage.assert_called_once()
        title, body = self.host.tray.showMessage.call_args.args[:2]
        self.assertEqual((result[0]["name"], result[0]["text"]), (title, body))
        self.assertIn("模拟超时", body)
        self.assertEqual(self.host.tray_target, "id")
