"""One Windows tray owner. No table widgets or QtCharts until a native tool is opened."""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import threading
from ctypes import wintypes

from PySide6.QtCore import QObject, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from app import qt_console as qt
from app.web_server import WebServer
from rpa_monitor.robot_watch import RobotWatch
from rpa_monitor.web_actions import WebActions
from rpa_monitor.web_records import WebRecords
from rpa_monitor.web_service import Service
from rpa_monitor.web_settings import WebSettings

_EVENT = "Local\\RpaSentinelOpenConsoleV2"


def _kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.OpenEventW.restype = wintypes.HANDLE
    kernel.SetEvent.argtypes = kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    return kernel


def activate_existing():
    kernel = _kernel()
    event = kernel.OpenEventW(2, False, _EVENT)
    if not event:
        return False
    try:
        return bool(kernel.SetEvent(event))
    finally:
        kernel.CloseHandle(event)


def _launch_browser(url):
    """A browser opened by ShellExecute must survive the tray's Windows Job."""
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-S", "-c",
             "import os,sys;os.startfile(sys.stdin.buffer.read().decode('ascii'))"],
            input=url.encode("ascii"), timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class NativeTools(qt.MainWindow):
    """The resident service remains the sole scheduler, tray and settings owner."""
    def _build_tray(self):
        self.tray = QSystemTrayIcon(self)
        self.setWindowIcon(qt._sentinel_icon())

    def __init__(self):
        super().__init__()
        self.scheduler.stop()
        self.setWindowTitle("RPA Sentinel · 本机高级工具")
        for button in (self.pause_button, self.restart_button, self.exit_button, self.scan_button,
                       self.save_button):
            button.hide()
        self.side_status.setText("由 Web 控制台管理巡检")

    def _web_settings(self):
        QMessageBox.information(self, "巡检设置", "请在 Web 控制台保存设置。")

    def save_settings(self):
        self._web_settings()

    def update_side_status(self):
        self.side_status.setText("由 Web 控制台管理巡检")

    def retry_selected(self):
        self.retry_row("")

    def retry_row(self, job_uuid):
        QMessageBox.information(self, "重试", "请在 Web 控制台操作，以便核对待触发的定时任务。")

    def closeEvent(self, event):
        event.ignore()
        self.hide()


class WebConsole(QObject, qt.TrayMessages):
    alerts = Signal(object)
    open_requested = Signal(str)
    restart_requested = Signal()
    browser_failed = Signal()

    def __init__(self):
        super().__init__()
        self.exit_requested = False
        self.native = None
        self.tray_target = ""
        self.tray_events = {}
        self.tray_queue = []
        self.row_by_id = {}
        self.handling_updates = qt.HandlingUpdateQueue()
        self.tray_timer = QTimer(self)
        self.tray_timer.setSingleShot(True)
        self.tray_timer.setInterval(8500)
        self.tray_timer.timeout.connect(self._show_next_tray_alert)
        self.tray = QSystemTrayIcon(qt._sentinel_icon(), self)
        self.tray.setToolTip("RPA Sentinel · 异常哨兵")
        self.menu = QMenu()
        self.menu.addAction("打开控制台", self.show)
        self.menu.addAction("暂停 / 继续巡检", self.toggle)
        self.menu.addAction("计划超时工具", lambda: self.open_tool("plans"))
        self.menu.addSeparator()
        self.menu.addAction("重启程序", self.restart)
        self.menu.addAction("退出程序", self.exit)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(lambda why: self.show() if why == QSystemTrayIcon.DoubleClick else None)
        self.tray.messageClicked.connect(lambda: self.open_url(self.tray_target))
        self.alerts.connect(self.show_scan_alerts)
        self.open_requested.connect(self.open_tool)
        self.browser_failed.connect(self.show_browser_error)
        self.restart_requested.connect(lambda: QTimer.singleShot(300, self.restart))
        self.service = Service(WebRecords(), WebSettings(), WebActions(), self.deliver,
                               self.open_requested.emit, self.restart_requested.emit)
        self.server = WebServer((qt.ROOT / "web/dist/live/index.html").read_bytes(), RobotWatch(), self.service)
        self.activation_handle = _kernel().CreateEventW(None, False, False, _EVENT) if os.name == "nt" else None
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.check_activation)
        if self.activation_handle:
            self.poll.start(800)
        self.threads = [threading.Thread(target=fn, args=args, daemon=True) for fn, args in (
            (self.server.serve_forever, (0.1,)), (self.server.monitor, (self.service.closing,)),
            (self.service.patrol, ()), (self.service.dispatch, ()))]
        for worker in self.threads:
            worker.start()
        self.tray.show()

    def windowIcon(self):
        return self.tray.icon()

    def deliver(self, notices):
        result = {"notifications": notices, "trayRows": qt._scan_tray_rows(notices)}
        entries = qt._tray_batch(result, set(), qt.HandlingUpdateQueue())
        self.alerts.emit(result)
        return [{"id": item["id"], "name": item["name"], "text": qt._tray_message(item)[1],
                 "at": qt.datetime.now().isoformat(timespec="microseconds")} for item in entries[:16]]

    @Slot()
    def check_activation(self):
        if _kernel().WaitForSingleObject(self.activation_handle, 0) == 0:
            self.show()

    def open_url(self, uid=""):
        if self.exit_requested:
            return
        url = self.server.origin + "/#sentinel=" + self.server.issue_ticket()
        if isinstance(uid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", uid):
            url += "&job=" + uid
        if os.name == "nt":
            threading.Thread(target=self._open_detached, args=(url,), daemon=True).start()
        elif not QDesktopServices.openUrl(QUrl(url)):
            self.show_browser_error()

    def _open_detached(self, url):
        if not _launch_browser(url):
            self.browser_failed.emit()

    @Slot()
    def show_browser_error(self):
        if not self.exit_requested:
            QMessageBox.warning(None, "异常哨兵", "无法打开默认浏览器，请检查关联设置后从托盘重试。")

    @Slot()
    def show(self):
        self.open_url()

    @Slot(str)
    def open_tool(self, key):
        if self.exit_requested:
            return
        if self.native is None:
            self.native = NativeTools()
        window = self.native
        {"plans": window.timeout_nav, "settings": window.settings_nav,
         "stats": window.statistics_nav, "monitor": window.monitor_nav}[key].click()
        window.restore_window()

    @Slot()
    def toggle(self):
        if self.exit_requested:
            return
        self.service.handle("pause", {"paused": not self.service.status()["paused"]})
        self.pause_feedback()

    def pause_feedback(self):
        self.tray.setToolTip("异常哨兵 · " + ("巡检已暂停" if self.service.prefs.get("paused") else "后台巡检"))

    @Slot()
    def restart(self):
        self.exit(restart=True)

    def _begin_exit(self, restart):
        # Native widgets and workers are tracked on this same Qt thread.
        tools = self.native
        if tools and (tools.workers or tools.handling_updates.has_work()
                      or tools.timeout_page.writing or tools.timeout_page.busy):
            return False
        # Same order as Service.dispatch: dispatcher before service state.
        # The HTTP server and RobotWatch also reserve an activity under idle.
        if not self.service.dispatched.acquire(blocking=False):
            return False
        try:
            with self.service.lock, self.server.idle:
                if self.service.job or self.server.calls:
                    return False
                if restart:
                    qt.start_restart_waiter()
                self.exit_requested = True
                self.service.closing.set()
                return True
        finally:
            self.service.dispatched.release()

    @Slot()
    def exit(self, restart=False):
        if self.exit_requested:
            return
        try:
            accepted = self._begin_exit(restart)
        except OSError:
            QMessageBox.warning(None, "异常哨兵", "重启等待程序启动失败。当前服务将继续运行。")
            return
        if not accepted:
            QMessageBox.information(None, "异常哨兵", "后台或高级工具仍有任务，请等待处理完成后重试。")
            return
        self.service.wake.set()
        self.server.changed.set()
        self.server.shutdown()
        if self.native:
            self.native.timeout_page.shutdown()
        self.tray_timer.stop()
        self.poll.stop()
        self.tray.hide()
        if self.activation_handle:
            _kernel().CloseHandle(self.activation_handle)
        self.server.server_close()
        QApplication.quit()
