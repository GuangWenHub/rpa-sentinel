"""Windows tray and single-instance owner for the loopback web console."""
from __future__ import annotations

import ctypes
from concurrent.futures import Future
from ctypes import wintypes as wt
from datetime import datetime
import json
import os
from pathlib import Path
import queue
import re
import struct
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__" or __package__ in (None, ""):
    sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from app.web_server import WebServer
from rpa_monitor.config import DATA_DIR
from rpa_monitor.recovery import is_pending
from rpa_monitor.robot_watch import RobotWatch
from rpa_monitor.rules import task_name as normalized_task_name
from rpa_monitor.storage import record_diagnostic
from rpa_monitor.web_actions import WebActions
from rpa_monitor.web_records import WebRecords
from rpa_monitor.failure_timeline import _SECRET
from rpa_monitor.web_service import Service
from rpa_monitor.web_settings import WebSettings
from rpa_monitor.yingdao import status_cn

_EVENT = "Local\\RpaSentinelOpenConsoleV2"


def _kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.argtypes = (wt.LPVOID, wt.BOOL, wt.BOOL, wt.LPCWSTR)
    kernel.CreateEventW.restype = wt.HANDLE
    kernel.OpenEventW.argtypes = (wt.DWORD, wt.BOOL, wt.LPCWSTR)
    kernel.OpenEventW.restype = wt.HANDLE
    kernel.SetEvent.argtypes = kernel.CloseHandle.argtypes = (wt.HANDLE,)
    kernel.WaitForSingleObject.argtypes = (wt.HANDLE, wt.DWORD)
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


def restart_after_process(parent_pid, command=None):
    """Wait for this host to actually exit before starting its replacement."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    kernel.CloseHandle.argtypes = [wt.HANDLE]
    handle = kernel.OpenProcess(0x100000, False, int(parent_pid))
    if handle:
        try:
            if kernel.WaitForSingleObject(handle, 60000) != 0: return 1
        finally: kernel.CloseHandle(handle)
    elif ctypes.get_last_error() != 87:  # nonexistent PID means already exited
        return 1
    command = command or [sys.executable, str(Path(__file__).resolve())]
    subprocess.Popen(command, cwd=str(ROOT), creationflags=subprocess.CREATE_NO_WINDOW,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return 0


def start_restart_waiter():
    # A normally detached child still inherits the Job Object and would be
    # killed on exit. Break away explicitly, then wait for the old GUI PID.
    return subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--restart-after", str(os.getpid())],
        cwd=str(ROOT), creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class WindowsProcessTree:
    """End our own background process tree on shutdown or unexpected host loss."""

    def __init__(self):
        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
                ("flags", wt.DWORD), ("min_ws", ctypes.c_size_t),
                ("max_ws", ctypes.c_size_t), ("active", wt.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", wt.DWORD),
                ("scheduling", wt.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("basic", BasicLimits), ("io", ctypes.c_ulonglong * 6),
                ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wt.LPCWSTR]
        kernel.CreateJobObjectW.restype = wt.HANDLE
        kernel.SetInformationJobObject.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
        kernel.CloseHandle.argtypes = [wt.HANDLE]
        kernel.GetCurrentProcess.restype = wt.HANDLE
        kernel.TerminateJobObject.argtypes = [wt.HANDLE, wt.UINT]
        self.kernel = kernel
        self.handle = kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            limits = ExtendedLimits()
            # Kill on close. Only the restart waiter and browser helper request breakaway.
            limits.basic.flags = 0x2000 | 0x800
            if not kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not kernel.AssignProcessToJobObject(self.handle, kernel.GetCurrentProcess()):
                raise ctypes.WinError(ctypes.get_last_error())
        except Exception:
            self.close()
            raise

    def terminate(self, exit_code=0):
        if self.handle and not self.kernel.TerminateJobObject(self.handle, exit_code):
            raise RuntimeError("无法结束巡检进程树")

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class Instance:
    """Reuse the old tray's activation event and lock location during upgrades."""

    def __init__(self):
        self.kernel = _kernel()
        self.lock = self.event = None

    def acquire(self):
        if activate_existing():
            return False
        # No sharing with either an existing desktop lock or another web process.
        # FILE_FLAG_DELETE_ON_CLOSE also releases a stale lock after a hard exit.
        k = self.kernel
        k.CreateFileW.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
        k.CreateFileW.restype = wt.HANDLE
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        path = DATA_DIR / "qt_console.lock"
        lock = k.CreateFileW(str(path), 0xC0000000, 0, None, 4, 0x04000000, None)
        if lock == wt.HANDLE(-1).value:
            error = ctypes.get_last_error()
            if error not in (5, 32, 33):
                raise ctypes.WinError(error)
            for _ in range(8):
                if activate_existing():
                    return False
                time.sleep(0.05)
            raise OSError("无法独占本机控制台锁")
        self.lock = lock
        ctypes.set_last_error(0)
        self.event = k.CreateEventW(None, False, False, _EVENT)
        if not self.event:
            raise ctypes.WinError(ctypes.get_last_error())
        if ctypes.get_last_error() == 183:  # another installation won the activation race
            k.SetEvent(self.event)
            return False
        return True

    def activated(self):
        return self.kernel.WaitForSingleObject(self.event, 0) == 0

    def close(self):
        for handle in (self.event, self.lock):
            if handle:
                self.kernel.CloseHandle(handle)
        self.lock = self.event = None


def text(value) -> str:
    return "" if value is None else str(value)


def parse_local_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(text(value).replace("Z", "+00:00"))
        return parsed.astimezone().replace(tzinfo=None) if parsed.tzinfo else parsed
    except (TypeError, ValueError):
        return None


_TRAY_KINDS = {"new_error", "analysis", "ai_failed"}
_TRAY_RETRY = {
    "accepted": "AI 自动重试已受理，结果待确认",
    "suggested": "AI 建议重试，未自动执行",
    "blocked": "AI 自动重试被规则拦截",
    "not_retried": "AI 未自动重试",
    "not_recommended": "AI 不建议重试，未自动执行",
    "ai_failed": "AI 分析失败，未自动重试",
    "failed": "AI 自动重试提交失败",
    "unknown": "AI 自动重试状态待核实",
}
_TRAY_LIMIT = 3


def _tray_text(value, limit=60):
    """Sanitize before shortening. System alerts can appear on the lock screen."""
    if not isinstance(value, str):
        return ""
    single = " ".join(value.replace("\x00", " ").split())
    safe = _SECRET.sub("[已遮盖]", single)
    safe = re.sub(r"""[【{（"']*\s*\[(?:已遮盖|已脱敏)\]\s*[】}）"']*""", " ", safe).strip()
    return safe if len(safe) <= limit else safe[:limit - 1] + "…"


def _tray_summary(value, task):
    """Reduce a platform error to one location and one relevant clause."""
    line = _tray_text(value, 2048)
    if not line:
        return ""
    if task and task != "未命名任务":
        # Only strip an explicit title, never digits or words embedded in the error.
        prefix = r"^(?:任务\s*[「【“]?|[「【“])" + re.escape(task) + r"[」】”]?(?=[，,:：\s]|执行失败|运行失败|失败|$)"
        line = re.sub(prefix, "", line).lstrip("，,:： ")
    line = re.sub(r"^(?:任务\s*)?[「【“]?\s*[」】”]?\s*(?:执行|运行)?失败[，,：: ]*", "", line)
    location = ""
    match = re.search(r"在【([^】]{1,32})】中?\s*第\s*(\d+)\s*行[：:，, ]*", line)
    if match:
        location = f"{match[1]}第{match[2]}行，"
        line = line[match.end():]
    line = re.sub(r"^(?:(?:出错|错误信息|错误|异常)\s*[:：]\s*)+", "", line.strip())
    clauses = [part.strip(" ，,。:：·") for part in re.split(r"[|｜；;。]", line)]
    useful = [part for part in clauses if part and not re.fullmatch(
        r"(?:已提交跳过|已提交|已完成|已跳过|成功|跳过)\s*[:：]?\s*\d+\s*(?:单|条|次|个)?", part)]
    issue = next((part for part in useful if re.search(
        r"(?:待处理或异常|待处理|异常|失败)\s*[:：]?\s*[1-9]\d*\s*(?:单|条|次|个)", part)), "")
    clause = issue or next((s for s in useful if re.search(r"超时|失败|缺失|错误|找不到|未找到|异常|无法", s)), "")
    clause = clause or next(iter(useful), "")
    if not clause or clause in ("发现新的需关注异常", "AI分析完成", "任务失败"):
        return ""
    return _tray_text(location + clause, 58)


def _tray_retry_state(item):
    """Only a structured acknowledgement proves submission. AI prose is never evidence."""
    retry = item.get("autoRetry")
    analysis = item.get("analysis") or {}
    if isinstance(retry, dict):
        if retry.get("submission") == "failed":
            return "failed"
        if retry.get("accepted") is True:
            return "accepted"
        if retry.get("accepted") is False and retry.get("blocked_reasons"):
            return "not_recommended" if analysis.get("allow_retry") is False else "blocked"
        return "unknown"
    if item.get("aiState") == "failed_waiting":
        return "unknown" if analysis else "ai_failed"
    if analysis.get("allow_retry") is True:
        return "suggested"
    if analysis.get("allow_retry") is False:
        return "not_recommended"
    if item.get("aiState") in ("pending", "done", "skipped_loop", "skipped_not_executed"):
        return "not_retried"
    return "unknown"


def _scan_tray_rows(notices):
    """Read just the selected alerts. Never retain a screenshot or a complete anomaly."""
    wanted = {text(n.get("jobUuid")) for n in notices
              if isinstance(n, dict) and n.get("jobUuid") and text(n.get("type")) in _TRAY_KINDS}
    if not wanted:
        return {}
    rows = {}
    try:
        with (DATA_DIR / "anomalies.ndjson").open(encoding="utf-8-sig") as stream:
            for line in stream:
                try:
                    item = json.loads(line)
                    job = item.get("job") or {}
                    uid = text(job.get("jobUuid"))
                    if uid not in wanted:
                        continue
                    wanted.remove(uid)
                    latest = status_cn((item.get("latestExecution") or {}).get("status"))
                    state = _tray_retry_state(item)
                    if (is_pending(item) and latest != "完成"
                            and (state == "accepted" or latest not in ("运行中", "等待调度", "停止中"))):
                        name = normalized_task_name(job)
                        summary = job.get("issueSummary") or job.get("remark") or job.get("message")
                        rows[uid] = {
                            "task": _tray_text(name, 60),
                            "when": parse_local_time(job.get("triggerTime") or item.get("firstSeenAt")),
                            "summary": _tray_summary(summary or (item.get("analysis") or {}).get("summary"), name),
                            "retryState": state,
                        }
                    if not wanted:
                        break
                except (ValueError, TypeError, AttributeError, OverflowError):
                    continue
    except (OSError, UnicodeError):
        return None
    return rows


def _tray_batch(result, seen):
    """Coalesce discovery and analysis by execution, keeping distinct follow-up events."""
    rows = result.get("trayRows")
    entries = {}
    for notice in result.get("notifications") or ():
        if not isinstance(notice, dict):
            continue
        uid, kind = text(notice.get("jobUuid")), text(notice.get("type"))
        is_task = bool(uid and kind in _TRAY_KINDS)
        if is_task and rows is not None and uid not in rows:
            continue
        row = (rows or {}).get(uid, {})
        name = _tray_text(row.get("task") or notice.get("title"), 60) or ("未命名任务" if is_task else "RPA 异常哨兵")
        message = _tray_text(notice.get("message"))
        state = text(notice.get("retryState") or row.get("retryState"))
        if state not in _TRAY_RETRY:
            state = "ai_failed" if kind == "ai_failed" else "unknown"
        key = (uid, kind) if is_task and kind == "new_error" else (uid or name, kind, message, state)
        if key in seen:
            continue
        entry = entries.setdefault(uid if is_task else key, {
            "id": uid, "name": name, "when": row.get("when"), "keys": set(),
            "summary": row.get("summary") or "", "state": state if is_task else "",
        })
        entry["keys"].add(key)
        if not is_task:
            entry["summary"] = message
        elif kind != "new_error":
            entry["state"] = state
        elif not entry["summary"]:
            entry["summary"] = _tray_summary(message, name)
    return list(entries.values())


def _tray_message(entry):
    summary = _tray_text(entry["summary"], 58) or "未返回错误摘要，请查看运行记录"
    lines = [summary]
    if entry["state"]:
        lines.append(_TRAY_RETRY[entry["state"]])
    if entry.get("more"):
        lines.append(f'另有 {entry["more"]} 条，请查看运行看板')
    return entry["name"], "\n".join(lines)


_CALLBACK = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(
    ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
_TRAY_MESSAGE = 0x8001
_WM_TIMER, _WM_CLOSE, _WM_ENDSESSION = 0x113, 0x10, 0x16
_DOUBLE_CLICK, _RIGHT_UP, _BALLOON_CLICK = 0x203, 0x205, 0x405
_NIM_ADD, _NIM_MODIFY, _NIM_DELETE = 0, 1, 2
_NIF_MESSAGE, _NIF_ICON, _NIF_TIP, _NIF_INFO = 1, 2, 4, 16
_APP_NAME = "RPA Sentinel · 异常哨兵"


class _WindowClass(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT), ("proc", _CALLBACK), ("clsExtra", ctypes.c_int), ("wndExtra", ctypes.c_int),
        ("instance", wt.HANDLE), ("icon", wt.HANDLE), ("cursor", wt.HANDLE), ("brush", wt.HANDLE),
        ("menu", wt.LPCWSTR), ("name", wt.LPCWSTR),
    ]


class _NotifyData(ctypes.Structure):
    _fields_ = [
        ("size", wt.DWORD), ("window", wt.HWND), ("id", wt.UINT), ("flags", wt.UINT),
        ("callback", wt.UINT), ("icon", wt.HANDLE), ("tip", wt.WCHAR * 128),
        ("state", wt.DWORD), ("mask", wt.DWORD), ("info", wt.WCHAR * 256),
        ("timeout", wt.UINT), ("title", wt.WCHAR * 64), ("kind", wt.DWORD),
        ("guid", ctypes.c_ubyte * 16), ("balloon", wt.HANDLE),
    ]


def _shield():
    """Small 32-bit DIB icon, independent of any installed resource files."""
    width = 32
    pixels = bytearray()
    pulse = [(5, 15), (11, 15), (14, 9), (18, 21), (21, 15), (27, 15)]
    for y in reversed(range(width)):
        for x in range(width):
            dx = abs(x - 15.5)
            if dx > 13 or y < 1 + dx * 0.36 or y > 30 - dx * dx * 0.08:
                pixels.extend((0, 0, 0, 0))
                continue
            hit = False
            for (x1, y1), (x2, y2) in zip(pulse, pulse[1:]):
                a, b = x2 - x1, y2 - y1
                t = max(0, min(1, ((x - x1) * a + (y - y1) * b) / (a * a + b * b)))
                if (x - x1 - t * a) ** 2 + (y - y1 - t * b) ** 2 <= 1.5:
                    hit = True
                    break
            pixels.extend((255, 255, 255, 255) if hit else (235, 99, 37, 255))
    header = struct.pack("<IIIHHIIIIII", 40, width, width * 2, 1, 32, 0, len(pixels), 0, 0, 0, 0)
    return header + pixels + bytes(4 * width)


def _utf16(value, units):
    return value.encode("utf-16-le", errors="replace")[:2 * units].decode("utf-16-le", errors="ignore")


def _message(message):
    ctypes.windll.user32.MessageBoxW(None, message, _APP_NAME, 0x30)


class WindowsTray:
    """One hidden Win32 window. The native menu and callbacks run on its owning thread."""

    def __init__(self, host):
        self.host = host
        self.user = u = ctypes.WinDLL("user32", use_last_error=True)
        kernel = _kernel()
        kernel.GetModuleHandleW.argtypes = (wt.LPCWSTR,)
        kernel.GetModuleHandleW.restype = wt.HANDLE
        self.module = kernel.GetModuleHandleW(None)
        self.notify = ctypes.WinDLL("shell32").Shell_NotifyIconW
        self.notify.argtypes = (wt.DWORD, ctypes.POINTER(_NotifyData))
        u.DefWindowProcW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        u.DefWindowProcW.restype = ctypes.c_ssize_t
        u.RegisterClassW.argtypes = (ctypes.POINTER(_WindowClass),)
        u.UnregisterClassW.argtypes = (wt.LPCWSTR, wt.HANDLE)
        u.CreateWindowExW.argtypes = (
            wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, wt.HWND, wt.HANDLE, wt.HANDLE, wt.LPVOID)
        u.CreateWindowExW.restype = wt.HWND
        u.SetTimer.argtypes = (wt.HWND, ctypes.c_size_t, wt.UINT, wt.LPVOID)
        u.SetTimer.restype = ctypes.c_size_t
        u.CreatePopupMenu.restype = wt.HANDLE
        u.AppendMenuW.argtypes = (wt.HANDLE, wt.UINT, ctypes.c_size_t, wt.LPCWSTR)
        u.TrackPopupMenu.argtypes = (wt.HANDLE, wt.UINT, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, wt.HWND, wt.LPVOID)
        u.PostMessageW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        u.CreateIconFromResourceEx.argtypes = (ctypes.c_char_p, wt.DWORD, wt.BOOL, wt.DWORD,
                                               ctypes.c_int, ctypes.c_int, wt.UINT)
        u.CreateIconFromResourceEx.restype = wt.HANDLE
        for fn in (u.SetForegroundWindow, u.DestroyWindow, u.DestroyMenu, u.DestroyIcon):
            fn.argtypes = (wt.HANDLE,)
        self.recreated = u.RegisterWindowMessageW("TaskbarCreated")
        self.callback = _CALLBACK(self._process)
        self.hwnd = self.icon = None
        self.installed = False
        self.retry_at = 0.0

    def _data(self, flags):
        data = _NotifyData()
        data.size = ctypes.sizeof(data)
        data.window, data.id, data.flags = self.hwnd, 1, flags
        return data

    def _install(self):
        data = self._data(_NIF_MESSAGE | _NIF_ICON | _NIF_TIP)
        data.callback, data.icon, data.tip = _TRAY_MESSAGE, self.icon, _APP_NAME
        self.installed = bool(self.notify(_NIM_ADD, ctypes.byref(data)))
        self.retry_at = time.monotonic() + 5

    def show_message(self, title, body):
        data = self._data(_NIF_INFO)
        data.title, data.info = _utf16(title, 63), _utf16(body, 255)
        data.kind, data.timeout = 4, 8500  # NIIF_USER uses our tray icon.
        if not self.notify(_NIM_MODIFY, ctypes.byref(data)):
            raise OSError("Windows notification unavailable")

    def _menu(self):
        u = self.user
        menu = u.CreatePopupMenu()
        if not menu:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            state = "继续巡检" if self.host.service.prefs.get("paused") else "暂停巡检"
            choices = ["打开控制台", state, "计划超时建议", "", "重启程序", "退出程序"]
            for i, label in enumerate(choices, 1):
                u.AppendMenuW(menu, 0 if label else 0x800, i, label)
            position = wt.POINT()
            u.GetCursorPos(ctypes.byref(position))
            u.SetForegroundWindow(self.hwnd)
            # TPM_NONOTIFY | TPM_RETURNCMD | TPM_RIGHTBUTTON
            command = u.TrackPopupMenu(menu, 0x182, position.x, position.y, 0, self.hwnd, None)
            u.PostMessageW(self.hwnd, 0, 0, 0)
        finally:
            u.DestroyMenu(menu)
        if command:
            self.host.command(command)

    def _process(self, hwnd, msg, wp, lp):
        try:
            if msg == _TRAY_MESSAGE:
                if lp == _DOUBLE_CLICK:
                    self.host.open_url()
                elif lp == _RIGHT_UP:
                    self._menu()
                elif lp == _BALLOON_CLICK:
                    self.host.open_url(self.host.tray_target)
            elif msg == _WM_TIMER:
                if not self.installed and time.monotonic() >= self.retry_at:
                    self._install()
                self.host.tick()
            elif msg == _WM_CLOSE:
                self.host.exit()
            elif msg == _WM_ENDSESSION and wp:
                self.user.PostQuitMessage(0)
            elif msg == self.recreated and self.recreated:
                self._install()
            else:
                return self.user.DefWindowProcW(hwnd, msg, wp, lp)
        except Exception as error:
            reference = record_diagnostic("web:tray", error)
            _message("托盘操作未完成，请重新核对。诊断编号 " + reference)
        return 0

    def run(self):
        u = self.user
        name = "RpaSentinelTrayWindow"
        cls = _WindowClass(proc=self.callback, instance=self.module, name=name)
        if not u.RegisterClassW(ctypes.byref(cls)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            self.hwnd = u.CreateWindowExW(0, name, _APP_NAME, 0, 0, 0, 0, 0, None, None, self.module, None)
            if not self.hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            image = _shield()
            self.icon = u.CreateIconFromResourceEx(image, len(image), True, 0x30000, 32, 32, 0)
            if not self.icon or not u.SetTimer(self.hwnd, 1, 500, None):
                raise ctypes.WinError(ctypes.get_last_error())
            self._install()
            self.host.start()
            msg = wt.MSG()
            while True:
                result = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result == -1:
                    raise ctypes.WinError(ctypes.get_last_error())
                if not result:
                    return int(msg.wParam)
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        finally:
            if self.hwnd:
                self.notify(_NIM_DELETE, ctypes.byref(self._data(0)))
                u.DestroyWindow(self.hwnd)
            if self.icon:
                u.DestroyIcon(self.icon)
            u.UnregisterClassW(name, self.module)

    def quit(self):
        self.user.PostQuitMessage(0)


class WebConsole:
    def __init__(self, instance):
        self.instance = instance
        self.tray = WindowsTray(self)
        self.commands = queue.SimpleQueue()
        self.exit_requested = False
        self.restart_at = 0
        self.tray_target = ""
        self.tray_events = {}
        self.tray_queue = []
        self.next_alert = 0.0
        self.threads = []
        html = (ROOT / "web/dist/live/index.html").read_bytes()
        self.service = Service(WebRecords(), WebSettings(), WebActions(), self.deliver,
                               lambda: self.commands.put(("restart", None)))
        self.robot_notice = None
        self.server = WebServer(html, RobotWatch(self.notify_robot), self.service)

    def start(self):
        for fn, args in ((self.server.serve_forever, (0.1,)), (self.server.monitor, (self.service.closing,)),
                         (self.service.patrol, ()), (self.service.dispatch, ())):
            worker = threading.Thread(target=fn, args=args, daemon=True)
            worker.start()
            self.threads.append(worker)
        self.open_url()

    def deliver(self, notices):
        """Return sanitized web events and pass the same notices to the tray thread."""
        entries = _tray_batch({"notifications": notices, "trayRows": _scan_tray_rows(notices)}, set())
        entries.sort(key=lambda e: e.get("when") or datetime.min, reverse=True)
        events = [{"id": item["id"], "name": item["name"], "text": _tray_message(item)[1],
                   "at": datetime.now().isoformat(timespec="microseconds")} for item in entries[:100]]
        if entries:
            self.commands.put(("alerts", entries))
        return events

    def notify_robot(self, title, body):
        """Called by the single monitor worker, outside the ledger lock."""
        receipt = Future()
        self.commands.put(("robot", (receipt, title, body)))
        try:
            receipt.result(timeout=13)
        except TimeoutError:
            receipt.cancel()  # If still queued, never display a stale transition.
            raise

    def _show_robot(self):
        receipt, title, body = self.robot_notice
        if receipt.cancelled():
            self.robot_notice = None
            return
        if not self.tray.installed or time.monotonic() < self.next_alert:
            return  # Allow the tray to re-register and the previous balloon to finish.
        self.robot_notice = None
        if not receipt.set_running_or_notify_cancel():
            return
        try:
            if len(body.encode("utf-16-le")) > 510:
                body = _utf16(body, 237) + "… 详见机器人状态"
            self.tray.show_message(title, body)
        except Exception as error:
            receipt.set_exception(error)
            return
        self.tray_target = "@robots"
        self.next_alert = time.monotonic() + 8.5
        receipt.set_result(None)

    def _enqueue(self, entries):
        seen = set(self.tray_events)
        pending = {}
        for item in self.tray_queue:
            seen.update(item["keys"])
            if item["id"]:
                pending[item["id"]] = item
        for entry in entries:
            if entry["keys"] <= seen:
                continue
            previous = pending.pop(entry["id"], None)
            if previous:
                entry["keys"].update(previous["keys"])
                entry["summary"] = entry["summary"] or previous["summary"]
                entry["more"] = previous.get("more", 0)
                self.tray_queue.remove(previous)
            entry["delayed"] = bool(self.tray_queue) or time.monotonic() < self.next_alert
            entry["expires"] = time.monotonic() + 30
            self.tray_queue.append(entry)
        if len(self.tray_queue) > _TRAY_LIMIT:
            self.tray_queue.sort(key=lambda e: e.get("when") or datetime.min, reverse=True)
            last = self.tray_queue[_TRAY_LIMIT - 1]
            for omitted in self.tray_queue[_TRAY_LIMIT:]:
                last["keys"].update(omitted["keys"])
                last["more"] = last.get("more", 0) + 1 + omitted.get("more", 0)
            del self.tray_queue[_TRAY_LIMIT:]
            for entry in self.tray_queue[1:]:
                entry["delayed"] = True

    def _show_next(self):
        # Windows keeps one active balloon click target. Don't overwrite it in a burst.
        while self.tray_queue and time.monotonic() >= self.next_alert:
            entry = self.tray_queue.pop(0)
            if time.monotonic() > entry["expires"]:
                continue
            uid = entry["id"]
            if uid and entry.get("delayed") and any(k[1] in _TRAY_KINDS and k[0] == uid for k in entry["keys"]):
                # A user may have handled a queued alert in the browser since discovery.
                latest = _scan_tray_rows([{"type": "new_error", "jobUuid": uid}])
                if latest is not None and uid not in latest:
                    continue
            try:
                self.tray.show_message(*_tray_message(entry))
            except (RuntimeError, OSError) as error:
                record_diagnostic("tray-notification", error)
                continue
            self.tray_events.update(dict.fromkeys(entry["keys"]))
            if len(self.tray_events) > 1024:
                self.tray_events = dict.fromkeys(list(self.tray_events)[-1024:])
            self.tray_target = uid
            self.next_alert = time.monotonic() + 8.5

    def tick(self):
        if self.exit_requested:
            return
        if self.instance.activated():
            self.open_url()
        while not self.commands.empty():
            command, data = self.commands.get_nowait()
            if command == "restart":
                # Let the HTTP restart response complete before checking for active writes.
                self.restart_at = time.monotonic() + 0.3
            elif command == "robot":
                if self.robot_notice and not self.robot_notice[0].done():
                    data[0].set_exception(RuntimeError("Robot notification pending"))
                else:
                    self.robot_notice = data
            elif command == "alerts":
                self._enqueue(data)
            elif command == "failed":
                _message("无法打开默认浏览器，请检查关联设置后从托盘重试。")
        if self.robot_notice:
            self._show_robot()
        if not self.robot_notice:
            self._show_next()
        if self.restart_at and self.restart_at <= time.monotonic():
            self.restart_at = 0
            self.exit(restart=True)

    def command(self, command):
        if self.exit_requested:
            return
        if command == 1:
            self.open_url()
        elif command == 2:
            self.service.handle("pause", {"paused": not self.service.status()["paused"]})
        elif command == 3:
            self.open_url(plans=True)
        elif command in (5, 6):
            self.exit(restart=command == 5)

    def open_url(self, uid="", *, plans=False):
        if self.exit_requested:
            return
        url = self.server.origin + "/#sentinel=" + self.server.issue_ticket()
        if plans:
            url += "&page=plans"
        elif uid == "@robots":
            url += "&page=robots"
        elif isinstance(uid, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", uid):
            url += "&job=" + uid

        def launch():
            if not _launch_browser(url):
                self.commands.put(("failed", None))

        threading.Thread(target=launch, daemon=True).start()

    def _begin_exit(self, restart):
        # Same order as Service.dispatch. The robot monitor and HTTP requests
        # also reserve their activity under server.idle before any side effects.
        if not self.service.dispatched.acquire(blocking=False):
            return False
        try:
            with self.service.lock, self.server.idle:
                if self.server.calls or self.service.busy():
                    return False
                if restart:
                    start_restart_waiter()
                self.exit_requested = True
                self.service.closing.set()
                return True
        finally:
            self.service.dispatched.release()

    def exit(self, restart=False):
        if self.exit_requested:
            return
        try:
            accepted = self._begin_exit(restart)
        except OSError:
            _message("重启等待程序启动失败。当前服务将继续运行。")
            return
        if not accepted:
            _message("后台仍有任务，请等待处理完成后重试。")
            return
        self.service.wake.set()
        self.server.changed.set()
        self.tray.quit()

    def run(self):
        try:
            return self.tray.run()
        finally:
            self.exit_requested = True
            self.service.closing.set()
            self.service.wake.set()
            self.server.changed.set()
            if self.threads:
                self.server.shutdown()
            self.server.server_close()
            self.service.shutdown()


def main():
    # A linked development checkout must not initialize credentials from the
    # desktop environment or start a second scheduler with empty ledgers.
    if (ROOT / ".git").is_file():
        _message("这是独立开发工作树。请从正式安装目录启动巡检，开发验证请使用隔离测试。")
        return 1
    if len(sys.argv) == 3 and sys.argv[1] == "--restart-after":
        return restart_after_process(int(sys.argv[2]))
    instance = Instance()
    tree = None
    code = 1
    try:
        if not instance.acquire():
            return 0
        if not (ROOT / "web/dist/live/index.html").is_file():
            _message("缺少正式页面。请在 web 目录执行 npm ci 和 npm run build。")
            return 1
        tree = WindowsProcessTree()
        initializer = ROOT / "app" / "初始化配置.ps1"
        if not (ROOT / ".env").exists() and initializer.is_file():
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(initializer),
                 "-ProjectDir", str(ROOT)], check=True, timeout=30,
                creationflags=subprocess.CREATE_NO_WINDOW, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        code = WebConsole(instance).run()
    except Exception as error:
        reference = record_diagnostic("web:startup", error)
        _message("无法启动或关闭哨兵，请检查本机权限和安装文件。诊断编号 " + reference)
    finally:
        instance.close()
        if tree:
            try:
                tree.terminate(code)
            finally:
                os._exit(code)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
