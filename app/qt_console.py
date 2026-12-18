from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QLockFile, QObject, QPoint, Qt, QThread, QTimer, QEvent, Signal, Slot
from PySide6.QtGui import QAction, QBrush, QColor, QCursor, QFont, QIcon, QKeySequence, QPainter, QPainterPath, QPen, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractButton,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsView,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)
from rpa_monitor.config import DATA_DIR
from rpa_monitor.rules import task_name as normalized_task_name
from rpa_monitor.storage import record_diagnostic
from rpa_monitor.recovery import is_pending
from rpa_monitor.timeout_suggestions import SECRET
from rpa_monitor.yingdao import status_cn
from rpa_monitor.scheduling import calculate_next_due, should_start_scheduled_scan


APP_STYLE = """
* { font-family: "Microsoft YaHei UI"; font-size: 13px; }
QMainWindow, QWidget#Root { background: #f4f6fa; color: #182230; }
QFrame#Sidebar { background: #111827; border: none; }
QLabel#Brand { color: white; font-size: 19px; font-weight: 700; }
QLabel#BrandSub { color: #94a3b8; font-size: 11px; }
QPushButton#NavButton { color: #cbd5e1; text-align: left; padding: 11px 14px; border: 0; border-radius: 8px; }
QPushButton#NavButton:hover { background: #1f2937; color: white; }
QPushButton#NavButton:checked { background: #2563eb; color: white; font-weight: 600; }
QLabel#SidebarHint { color: #94a3b8; padding: 8px; }
QLabel#PageTitle { font-size: 24px; font-weight: 700; color: #111827; }
QLabel#PageSub { color: #64748b; }
QFrame#Card, QFrame#Panel { background: white; border: 1px solid #e6eaf0; border-radius: 12px; }
QLabel#CardTitle { color: #64748b; font-size: 12px; }
QLabel#CardValue { color: #111827; font-size: 24px; font-weight: 700; }
QPushButton { background: white; border: 1px solid #d9dee8; border-radius: 7px; padding: 7px 12px; }
QPushButton:hover { border-color: #94a3b8; background: #f8fafc; }
QPushButton:disabled { color: #94a3b8; background: #f1f5f9; }
QPushButton#Primary { color: white; background: #2563eb; border-color: #2563eb; font-weight: 600; }
QPushButton#Primary:hover { background: #1d4ed8; }
QPushButton#Danger { color: #b42318; background: #fff7f6; border-color: #fecaca; }
QPushButton#RowAction { padding: 4px 8px; font-size: 11px; min-width: 52px; }
QPushButton#ResolveAction:checked { color: white; background: #16a34a; border-color: #16a34a; }
QPushButton#IgnoreAction:checked { color: #92400e; background: #fef3c7; border-color: #f59e0b; }
QPushButton#ViewButton { border: 0; border-radius: 7px; color: #64748b; padding: 7px 11px; }
QPushButton#ViewButton:checked { background: #e8f0ff; color: #1d4ed8; font-weight: 600; }
QLineEdit, QComboBox, QSpinBox, QTextEdit { background: white; border: 1px solid #d9dee8; border-radius: 7px; padding: 7px; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QTextEdit:focus { border-color: #3b82f6; }
QTableWidget { background: white; border: 0; gridline-color: #edf0f4; selection-background-color: #e8f0ff; selection-color: #182230; }
QHeaderView::section { background: #f8fafc; color: #64748b; border: 0; border-bottom: 1px solid #e5e9f0; padding: 9px; font-weight: 600; }
QTableWidget::item { padding: 8px; border-bottom: 1px solid #f0f2f5; }
QScrollBar:vertical { width: 10px; background: transparent; }
QScrollBar::handle:vertical { background: #cbd5e1; min-height: 24px; border-radius: 5px; }
QCheckBox { spacing: 8px; }
QToolTip { background: #111827; color: white; border: 0; padding: 6px; }
"""


def text(value) -> str:
    return "" if value is None else str(value)


def parse_local_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(text(value).replace("Z", "+00:00"))
        return parsed.astimezone().replace(tzinfo=None) if parsed.tzinfo else parsed
    except (TypeError, ValueError):
        return None


def display_row(record: dict, wrapped: bool) -> dict:
    job = record.get("job", {}) if wrapped else record
    analysis = record.get("analysis") or {} if wrapped else {}
    ai_state = {
        "failed_waiting": "待人工判断",
        "done": "已分析",
        "skipped_loop": "循环任务不分析",
        "skipped_not_executed": "未执行，待人工核对",
        "filtered": "未达关注条件",
        "pending": "待分析",
    }.get(text(record.get("aiState")), text(record.get("aiState")))
    handling = text(record.get("handlingStatus")) if wrapped else ""
    if wrapped and not handling:
        handling = "resolved" if record.get("resolved") else "pending"
    ai_result = text(analysis.get("summary"))
    if not ai_result and text(record.get("aiError")):
        ai_result = "分析失败：" + text(record.get("aiError"))
    return {
        "job_uuid": text(job.get("jobUuid")),
        "trigger_time": text(job.get("triggerTime")),
        "task_name": normalized_task_name(job),
        "robot": text(job.get("robotClientName")),
        "status": text(job.get("statusCn") or job.get("status")),
        "consecutive": text(job.get("consecutiveErrorCount")),
        "ai_state": ai_state,
        "ai_result": ai_result or ai_state,
        "summary": text(job.get("issueSummary") or analysis.get("summary") or job.get("remark") or job.get("message")),
        "resolved": bool(record.get("resolved")) if wrapped else False,
        "handling": handling,
        "screenshot": text(job.get("screenshotPath")),
        "analysis": analysis,
        "wrapped": wrapped,
        "raw": record,
    }


_TRAY_MASK = re.compile(
    r"""(?i)(?:authorization|(?:set-)?cookie|password|passwd|secret|token|api[ _-]?key|access[ _-]?key(?:[ _-]?id)?|口令|密码|密钥|令牌)["']?\s*[:=：].*"""
)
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
    safe = SECRET.sub("[已遮盖]", _TRAY_MASK.sub("[已遮盖]", single))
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
    """Read only on the scan worker. Do not retain screenshots or whole anomaly records."""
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


def _tray_batch(result, seen, handling):
    """Coalesce discovery and analysis by execution, keeping distinct follow-up events."""
    rows = result.get("trayRows")
    entries = {}
    for notice in result.get("notifications") or ():
        if not isinstance(notice, dict):
            continue
        uid, kind = text(notice.get("jobUuid")), text(notice.get("type"))
        is_task = bool(uid and kind in _TRAY_KINDS)
        if is_task and ((rows is not None and uid not in rows)
                        or handling.displayed_value(uid, "pending") != "pending"):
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


def _sentinel_icon():
    """Match the shield and pulse used in the local console."""
    pixmap = QPixmap(88, 88)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.scale(2, 2)
    painter.translate(2, 0)
    shield = QPainterPath()
    shield.moveTo(20, 2)
    shield.lineTo(37, 8)
    shield.lineTo(37, 20)
    shield.quadTo(37, 33, 20, 42)
    shield.quadTo(3, 33, 3, 20)
    shield.lineTo(3, 8)
    shield.closeSubpath()
    painter.fillPath(shield, QColor("#427bff"))
    painter.setClipPath(shield)
    painter.fillRect(20, 0, 20, 44, QColor("#2c5ce7"))
    painter.setPen(QPen(QColor("white"), 3.1, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    pulse = QPainterPath()
    pulse.moveTo(8, 21)
    for x, y in ((14, 21), (18, 13), (22, 28), (26, 21), (32, 21)):
        pulse.lineTo(x, y)
    painter.drawPath(pulse)
    painter.end()
    return QIcon(pixmap)


class FilterHeader(QHeaderView):
    filter_requested = Signal(int, QPoint)

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self.active_columns: set[int] = set()
        self.setSectionsClickable(True)

    def set_filter_active(self, column: int, active: bool):
        if active:
            self.active_columns.add(column)
        else:
            self.active_columns.discard(column)
        self.viewport().update()

    def paintSection(self, painter: QPainter, rect, logical_index: int):
        super().paintSection(painter, rect, logical_index)
        painter.save()
        painter.setPen(QColor("#2563eb" if logical_index in self.active_columns else "#94a3b8"))
        painter.drawText(rect.adjusted(0, 0, -7, -3), Qt.AlignRight | Qt.AlignBottom, "▾")
        painter.restore()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            column = self.logicalIndexAt(event.position().toPoint())
            if column >= 0:
                self.filter_requested.emit(column, self.viewport().mapToGlobal(event.position().toPoint()))
                return
        super().mousePressEvent(event)


def restart_after_process(parent_pid, command=None):
    """Wait for this GUI to actually exit before starting its replacement."""
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x100000, False, int(parent_pid))
    if handle:
        try:
            if kernel.WaitForSingleObject(handle, 60000) != 0: return 1
        finally: kernel.CloseHandle(handle)
    elif ctypes.get_last_error() != 87:  # nonexistent PID means already exited
        return 1
    command = command or [sys.executable, str(Path(__file__).resolve()), "--web"]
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
    """Own only a worker's suspended process and the children it later creates."""

    def __init__(self, process=None):
        import ctypes
        from ctypes import wintypes

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong),
                ("flags", wintypes.DWORD), ("min_ws", ctypes.c_size_t),
                ("max_ws", ctypes.c_size_t), ("active", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                ("scheduling", wintypes.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("basic", BasicLimits), ("io", ctypes.c_ulonglong * 6),
                ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.kernel = kernel
        self.handle = kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            limits = ExtendedLimits()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if process is None:
                # Only the restart waiter and isolated browser launcher request breakaway.
                # Ordinary workers stay in the application job as before.
                limits.basic.flags |= 0x800  # JOB_OBJECT_LIMIT_BREAKAWAY_OK
            if not kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
                raise ctypes.WinError(ctypes.get_last_error())
            if not kernel.AssignProcessToJobObject(self.handle, int(process._handle) if process is not None else kernel.GetCurrentProcess()):
                raise ctypes.WinError(ctypes.get_last_error())
            if process is None:
                return
            native = ctypes.WinDLL("ntdll")
            native.NtResumeProcess.argtypes = [wintypes.HANDLE]
            native.NtResumeProcess.restype = ctypes.c_long
            if native.NtResumeProcess(int(process._handle)) < 0:
                raise RuntimeError("无法启动已托管的后台进程")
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


class CliWorker(QObject):
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, arguments: list[str], stdin_payload: str | None = None):
        super().__init__()
        self.arguments = arguments
        self.stdin_payload = stdin_payload
        self.stop_requested = threading.Event()
        self.stop_deadline = 0.0

    def request_stop(self, grace_seconds: float = 0):
        # Called directly from the UI: the worker event loop is busy communicating.
        self.stop_deadline = time.monotonic() + max(0, grace_seconds)
        self.stop_requested.set()

    @staticmethod
    def stop_process(process, tree=None):
        if tree:
            tree.close()
        if process.poll() is None:
            process.kill()

    def run(self) -> None:
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(SRC) + (os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else "")
        environment["PYTHONUTF8"] = "1"
        environment["PYTHONIOENCODING"] = "utf-8"
        try:
            if self.stop_requested.is_set() and time.monotonic() >= self.stop_deadline:
                raise RuntimeError("程序退出，后台操作已取消")
            process = subprocess.Popen(
                [sys.executable, "-m", "rpa_monitor.cli", *self.arguments],
                cwd=ROOT,
                env=environment,
                stdin=subprocess.PIPE if self.stdin_payload is not None else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=(getattr(subprocess, "CREATE_NO_WINDOW", 0)
                               | (0x4 if os.name == "nt" else 0)),  # CREATE_SUSPENDED
            )
            cancelled = False
            tree = None
            try:
                if os.name == "nt":
                    tree = WindowsProcessTree(process)
                while True:
                    if self.stop_requested.is_set() and time.monotonic() >= self.stop_deadline:
                        self.stop_process(process, tree)
                        cancelled = True
                    try:
                        payload, self.stdin_payload = self.stdin_payload, None
                        if payload is None:
                            stdout, stderr = process.communicate(timeout=0.2 if not cancelled else 2)
                        else:
                            stdout, stderr = process.communicate(input=payload, timeout=0.2 if not cancelled else 2)
                        break
                    except subprocess.TimeoutExpired:
                        if cancelled:
                            raise RuntimeError("后台进程取消后未及时释放输出管道")
                if cancelled:
                    raise RuntimeError("程序退出，后台操作已取消")
            finally:
                if process.poll() is None:
                    self.stop_process(process, tree)
                    process.wait(timeout=5)
                if tree:
                    tree.close()
                for stream in (process.stdout, process.stderr):
                    if stream:
                        stream.close()
            lines = [line for line in stdout.splitlines() if line.strip()]
            if not lines:
                raise RuntimeError("后台程序没有返回数据。" + stderr.strip())
            payload = json.loads(lines[-1])
            if process.returncode or (isinstance(payload, dict) and payload.get("ok") is False):
                raise RuntimeError(text(payload.get("error")) or stderr.strip() or "后台操作失败")
            if self.arguments[:1] == ["scan"] and isinstance(payload, dict) and payload.get("notifications"):
                payload["trayRows"] = _scan_tray_rows(payload["notifications"])
            self.finished.emit(payload)
        except Exception as exc:
            self.failed.emit(str(exc))


class HandlingUpdateQueue:
    def __init__(self):
        self.pending: dict[str, str] = {}
        self.active: tuple[str, str] | None = None
        self.last_job_uuid = ""

    def enqueue(self, job_uuid: str, value: str) -> None:
        self.pending[job_uuid] = value
        self.last_job_uuid = job_uuid

    def take_next(self) -> tuple[str, str] | None:
        if self.active or not self.pending:
            return None
        job_uuid = next(iter(self.pending))
        self.active = (job_uuid, self.pending.pop(job_uuid))
        return self.active

    def complete(self) -> None:
        self.active = None

    def has_work(self) -> bool:
        return bool(self.active or self.pending)

    def displayed_value(self, job_uuid: str, confirmed: str) -> str:
        if job_uuid in self.pending:
            return self.pending[job_uuid]
        if self.active and self.active[0] == job_uuid:
            return self.active[1]
        return confirmed


def handling_history_icon(redo=False) -> QIcon:
    pixmap = QPixmap(22, 22)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QPen(QColor("#475569"), 2, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
    if redo:
        painter.translate(22, 0)
        painter.scale(-1, 1)
    path = QPainterPath()
    path.moveTo(5, 7)
    path.cubicTo(21, 2, 23, 21, 9, 18)
    path.moveTo(5, 7)
    path.lineTo(6, 2)
    path.moveTo(5, 7)
    path.lineTo(10, 9)
    painter.drawPath(path)
    painter.end()
    return QIcon(pixmap)


class CommandHandler(QObject):
    def __init__(self, on_success, on_error, parent=None):
        super().__init__(parent)
        self.on_success = on_success
        self.on_error = on_error

    @Slot(object)
    def succeeded(self, payload):
        self.on_success(payload)

    @Slot(str)
    def failed(self, message: str):
        self.on_error(message)


class DialogButtonTooltips(QObject):
    def eventFilter(self, watched, event):
        if event.type() == QEvent.Show and isinstance(watched, QMessageBox):
            for button in watched.buttons():
                standard = watched.standardButton(button)
                if standard in (QMessageBox.Yes, QMessageBox.Ok, QMessageBox.Save, QMessageBox.Retry):
                    button.setToolTip("确认“" + watched.windowTitle() + "”中说明的操作；请先核对对象和影响。")
                else:
                    button.setToolTip("取消当前操作或关闭提示，不执行确认动作。")
        return False


class ZoomImageDialog(QDialog):
    def __init__(self, path: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("异常截图 · 滚轮缩放")
        self.resize(1100, 760)
        layout = QVBoxLayout(self)
        self.view = QGraphicsView()
        self.view.setToolTip("滚轮放大或缩小截图；按住鼠标拖动查看其他区域。")
        self.view.setDragMode(QGraphicsView.ScrollHandDrag)
        self.scene = QGraphicsScene(self)
        self.view.setScene(self.scene)
        pixmap = QPixmap(path)
        self.scene.addItem(QGraphicsPixmapItem(pixmap))
        self.view.fitInView(self.scene.itemsBoundingRect(), Qt.KeepAspectRatio)
        original_wheel = self.view.wheelEvent

        def wheel(event):
            factor = 1.18 if event.angleDelta().y() > 0 else 0.85
            self.view.scale(factor, factor)

        self.view.wheelEvent = wheel
        layout.addWidget(self.view)


class RecycleDialog(QDialog):
    restore_requested = Signal(str)

    def __init__(self, rows: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("异常回收站")
        self.resize(920, 540)
        layout = QVBoxLayout(self)
        title = QLabel(f"回收站 · {len(rows)} 条记录")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["触发时间", "任务名称", "机器人", "状态"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        for raw in rows:
            row = display_row(raw, True)
            index = self.table.rowCount()
            self.table.insertRow(index)
            for column, value in enumerate((row["trigger_time"], row["task_name"], row["robot"], row["status"])):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setData(Qt.UserRole, row["job_uuid"])
                self.table.setItem(index, column, item)
        layout.addWidget(self.table)
        actions = QHBoxLayout()
        actions.addStretch()
        close = QPushButton("关闭")
        restore = QPushButton("恢复选中记录")
        restore.setObjectName("Primary")
        close.setToolTip("关闭回收站窗口，不改变记录状态。")
        restore.setToolTip("将选中记录移回异常列表，保留原处理方式和证据。")
        self.table.setToolTip("点击选择要恢复的记录，再点击恢复选中记录。")
        for button in self.table.findChildren(QAbstractButton):
            button.setToolTip("选择表格记录；恢复前请核对具体选中行。")
        close.clicked.connect(self.reject)
        restore.clicked.connect(self.restore)
        actions.addWidget(close)
        actions.addWidget(restore)
        layout.addLayout(actions)

    def restore(self):
        index = self.table.currentRow()
        if index < 0:
            QMessageBox.information(self, "恢复记录", "请先选择一条记录。")
            return
        self.restore_requested.emit(text(self.table.item(index, 0).data(Qt.UserRole)))


class TrayMessages:
    """Shared delivery for the resident service and the standalone desktop tools."""
    def show_scan_alerts(self, result):
        if self.exit_requested:
            return
        seen = set(self.tray_events)
        for waiting in self.tray_queue:
            seen.update(waiting["keys"])
        entries = _tray_batch(result, seen, self.handling_updates)
        if not entries:
            return
        # Windows exposes one current tray-click target. Pace a small, fresh
        # selection instead of overwriting the target or replaying a whole backfill.
        pending = {entry["id"]: entry for entry in self.tray_queue if entry["id"]}
        for entry in entries:
            previous = pending.pop(entry["id"], None)
            if previous:
                entry["keys"].update(previous["keys"])
                entry["summary"] = entry["summary"] or previous["summary"]
                entry["more"] = previous.get("more", 0)
                self.tray_queue.remove(previous)
            entry["expires"] = time.monotonic() + 30
            self.tray_queue.append(entry)
        if len(self.tray_queue) > _TRAY_LIMIT:
            self.tray_queue.sort(key=lambda e: e.get("when") or datetime.min, reverse=True)
            last = self.tray_queue[_TRAY_LIMIT - 1]
            for omitted in self.tray_queue[_TRAY_LIMIT:]:
                last["keys"].update(omitted["keys"])
                last["more"] = last.get("more", 0) + 1 + omitted.get("more", 0)
            del self.tray_queue[_TRAY_LIMIT:]
        if not self.tray_timer.isActive():
            self._show_next_tray_alert()

    def _show_next_tray_alert(self):
        while self.tray_queue and not self.exit_requested:
            entry = self.tray_queue.pop(0)
            uid = entry["id"]
            row = self.row_by_id.get(uid, {})
            handling = row.get("handling") or "pending"
            if time.monotonic() > entry["expires"] or (
                    uid and self.handling_updates.displayed_value(uid, handling) != "pending"):
                continue
            title, body = _tray_message(entry)
            try:
                self.tray.showMessage(title, body, self.windowIcon(), 8000)
            except (RuntimeError, OSError) as error:
                record_diagnostic("tray-notification", error)
                continue
            self.tray_events.update(dict.fromkeys(entry["keys"]))
            if len(self.tray_events) > 1024:
                self.tray_events = dict.fromkeys(list(self.tray_events)[-1024:])
            self.tray_target, self.tray_since = uid, entry["when"]
            self.tray_timer.start()
            break

    def _drop_tray_alert(self, uid):
        self.tray_queue = [entry for entry in self.tray_queue if entry["id"] != uid]


class MainWindow(QMainWindow, TrayMessages):
    def __init__(self, start_hidden: bool = False):
        super().__init__()
        self.setWindowTitle("RPA Sentinel · 异常哨兵")
        self.resize(1480, 900)
        self.setMinimumSize(1120, 700)
        self.start_hidden = start_hidden
        self.tray_target = self.tray_focus = ""
        self.tray_since: datetime | None = None
        self.tray_events: dict[tuple, None] = {}
        self.tray_queue: list[dict] = []
        self.tray_timer = QTimer(self)
        self.tray_timer.setSingleShot(True)
        self.tray_timer.setInterval(8500)
        self.tray_timer.timeout.connect(self._show_next_tray_alert)
        self.exit_requested = False
        self.force_exit_callback = None
        self.restart_requested = False
        self.current_view = "attention"
        self.rows: list[dict] = []
        self.record_generation = 0
        self.row_by_id: dict[str, dict] = {}
        self.visible_row_by_id: dict[str, int] = {}
        self.history_before = ""
        self.history_has_more = False
        self.history_loading = False
        self.rendering_rows = False
        self.details_timer = QTimer(self)
        self.details_timer.setSingleShot(True)
        self.details_timer.setInterval(150)
        self.details_timer.timeout.connect(self.show_selected)
        self.column_filters: dict[int, str] = {}
        self.settings: dict = {}
        self.next_due: datetime | None = None
        self.last_scan_at: datetime | None = None
        self.scan_in_progress = False
        self.sync_in_progress = False
        self.bulk_loop_in_progress = False
        self.last_sync_summary = ""
        self.refresh_in_progress = False
        self.refresh_requested = False
        self.refresh_requested_job_uuid = ""
        self.restore_job_uuid = ""
        self.restore_scroll_value: int | None = None
        self.handling_updates = HandlingUpdateQueue()
        self.handling_revision = 0
        self.handling_undo: list[dict] = []
        self.handling_redo: list[dict] = []
        self.handling_history_active = None
        self.workers: set[tuple[QThread, CliWorker, CommandHandler]] = set()
        self.busy_count = 0
        self.exit_timer = QTimer(self)
        self.exit_timer.setInterval(100)
        self.exit_timer.timeout.connect(self._finish_exit_when_idle)
        self._build_ui()
        self._build_tray()
        self._apply_tooltips()
        self._bind()
        self.dialog_tooltips = DialogButtonTooltips(self)
        QApplication.instance().installEventFilter(self.dialog_tooltips)
        self.scheduler = QTimer(self)
        self.scheduler.setInterval(1_000)
        self.scheduler.timeout.connect(self.on_schedule_tick)
        self.scheduler.start()
        self.run_cli(["settings-get"], self.settings_loaded, "读取设置")

    def _build_ui(self):
        from app.statistics_page import StatisticsPage, StatisticsRulesPage
        from app.plan_timeout_page import PlanTimeoutPage
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        shell = QHBoxLayout(root)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(224)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(18, 24, 18, 18)
        brand = QLabel("RPA Sentinel")
        brand.setObjectName("Brand")
        sub = QLabel("异常发现 · 分析 · 处置")
        sub.setObjectName("BrandSub")
        side.addWidget(brand)
        side.addWidget(sub)
        side.addSpacing(28)
        self.monitor_nav = self._nav_button("运行看板")
        self.settings_nav = self._nav_button("巡检设置")
        self.statistics_nav = self._nav_button("运行统计")
        self.statistics_rules_nav = self._nav_button("统计口径")
        self.statistics_nav.setToolTip("查看全部本地记录的月度、周度、自定义区间成功率；支持关键词搜索、多选RPA和每日失败月历。")
        self.statistics_rules_nav.setToolTip("设置循环任务、重试和停止统计口径，预览并清理统计结果缓存。")
        self.monitor_nav.setChecked(True)
        side.addWidget(self.monitor_nav)
        side.addWidget(self.settings_nav)
        side.addWidget(self.statistics_nav)
        side.addWidget(self.statistics_rules_nav)
        self.timeout_nav = self._nav_button("计划超时建议")
        self.timeout_nav.setToolTip("直接读取计划可自动连接 EgoLite，手动授权后可预览写入和撤回。")
        side.addWidget(self.timeout_nav)
        side.addStretch()
        self.side_status = QLabel("● 正在初始化")
        self.side_status.setObjectName("SidebarHint")
        self.side_status.setWordWrap(True)
        side.addWidget(self.side_status)
        self.pause_button = QPushButton("暂停巡检")
        side.addWidget(self.pause_button)
        self.exit_button = QPushButton("退出巡检")
        self.exit_button.setToolTip("停止巡检并退出程序，结束本程序的后台Python、PowerShell及子进程；本地保存最多等待5秒。")
        side.addWidget(self.exit_button)
        self.restart_button = QPushButton("重启程序")
        self.restart_button.setToolTip("结束当前哨兵并重新打开窗口，保留已保存设置和暂停状态；本地保存最多等待5秒。未保存的界面输入不会保存，不停止影刀业务任务。")
        side.addWidget(self.restart_button)
        shell.addWidget(sidebar)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_monitor_page())
        self.pages.addWidget(self._build_settings_page())
        self.statistics_page = StatisticsPage(self)
        self.statistics_rules_page = StatisticsRulesPage(self)
        self.pages.addWidget(self.statistics_page)
        self.pages.addWidget(self.statistics_rules_page)
        self.timeout_page = PlanTimeoutPage(self)
        self.pages.addWidget(self.timeout_page)
        shell.addWidget(self.pages, 1)

    def _nav_button(self, label: str) -> QPushButton:
        button = QPushButton(label)
        button.setObjectName("NavButton")
        button.setCheckable(True)
        button.setAutoExclusive(True)
        return button

    def _build_monitor_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(26, 22, 26, 22)
        layout.setSpacing(14)
        heading = QHBoxLayout()
        head_text = QVBoxLayout()
        title = QLabel("运行看板")
        title.setObjectName("PageTitle")
        self.subtitle = QLabel("正在读取本地运行数据…")
        self.subtitle.setObjectName("PageSub")
        head_text.addWidget(title)
        head_text.addWidget(self.subtitle)
        heading.addLayout(head_text)
        heading.addStretch()
        self.next_run = QLabel("下次巡检  --")
        self.next_run.setStyleSheet("color:#2563eb;font-weight:600;padding:8px 12px;background:#e8f0ff;border-radius:8px")
        self.last_run = QLabel("上次巡检  --")
        self.last_run.setStyleSheet("color:#475569;font-weight:600;padding:8px 12px;background:#eef2f7;border-radius:8px")
        self.scan_button = QPushButton("立即巡检")
        self.scan_button.setObjectName("Primary")
        heading.addWidget(self.last_run)
        heading.addWidget(self.next_run)
        heading.addWidget(self.scan_button)
        layout.addLayout(heading)

        cards = QHBoxLayout()
        self.attention_value = self._stat_card(cards, "需关注异常", "0", "#dc2626")
        self.error_value = self._stat_card(cards, "全部异常", "0", "#d97706")
        self.running_value = self._stat_card(cards, "正在运行", "0", "#2563eb")
        self.total_value = self._stat_card(cards, "当前视图", "0", "#0f766e")
        layout.addLayout(cards)

        toolbar = QHBoxLayout()
        self.view_buttons: dict[str, QPushButton] = {}
        for key, label in (("attention", "需关注"), ("errors", "全部异常"), ("all", "全部记录")):
            button = QPushButton(label)
            button.setObjectName("ViewButton")
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setChecked(key == "attention")
            self.view_buttons[key] = button
            toolbar.addWidget(button)
        toolbar.addSpacing(10)
        self.undo_action = QAction(handling_history_icon(), "撤销", self)
        self.redo_action = QAction(handling_history_icon(True), "重做", self)
        self.undo_action.setShortcuts([QKeySequence("Ctrl+Z")])
        self.redo_action.setShortcuts([QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")])
        self.undo_action.triggered.connect(lambda: self.replay_handling("undo"))
        self.redo_action.triggered.connect(lambda: self.replay_handling("redo"))
        for action in (self.undo_action, self.redo_action):
            action.setEnabled(False)
            self.addAction(action)
            button = QToolButton()
            button.setDefaultAction(action)
            button.setToolButtonStyle(Qt.ToolButtonIconOnly)
            button.setFixedWidth(32)
            toolbar.addWidget(button)
        self.update_handling_history_actions()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索已加载记录的任务、机器人或错误摘要")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(260)
        toolbar.addWidget(self.search, 1)
        self.columns_button = QToolButton()
        self.columns_button.setText("显示列")
        self.columns_button.setPopupMode(QToolButton.InstantPopup)
        toolbar.addWidget(self.columns_button)
        self.recycle_button = QPushButton("回收站")
        toolbar.addWidget(self.recycle_button)
        self.refresh_button = QPushButton("刷新")
        self.refresh_button.setToolTip("重新读取本地记录并刷新当前列表；不会查询影刀或同步重试结果。")
        toolbar.addWidget(self.refresh_button)
        self.sync_button = QPushButton("同步")
        self.sync_button.setToolTip("全量补查本地待处理异常。连接影刀后，也读取控制台提供的重试关联，确认对应执行成功后标为已解决。不触发重试或AI分析。")
        toolbar.addWidget(self.sync_button)
        self.sync_login_button = QPushButton("连接影刀")
        self.sync_login_button.setToolTip("在影刀页插件内点「手动授权给哨兵」，供同步核对重试关联。授权仅在本次哨兵会话使用。")
        toolbar.addWidget(self.sync_login_button)
        self.ignore_loops_button = QPushButton("循环任务无需处理")
        self.ignore_loops_button.setToolTip("将本地全部待处理循环异常一键标为无需处理，包括未加载的历史及未达关注阈值的记录；跳过已解决、已忽略和回收站记录。显示数量后确认，不删除记录、不操作影刀任务。批量操作不进入单条撤销历史。")
        toolbar.addWidget(self.ignore_loops_button)
        layout.addLayout(toolbar)

        splitter = QSplitter(Qt.Vertical)
        table_panel = QFrame()
        table_panel.setObjectName("Panel")
        table_layout = QVBoxLayout(table_panel)
        table_layout.setContentsMargins(1, 1, 1, 1)
        self.table = QTableWidget(0, 8)
        self.headers = ["触发时间", "任务名称", "执行机器人", "运行状态", "连续异常", "AI 状态", "错误摘要", "处理方式"]
        self.table.setHorizontalHeaderLabels(self.headers)
        self.filter_header = FilterHeader(self.table)
        self.table.setHorizontalHeader(self.filter_header)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Fixed)
        for column, width in ((0, 180), (2, 150), (3, 85), (4, 90)):
            self.table.setColumnWidth(column, width)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(7, QHeaderView.Fixed)
        self.table.setColumnWidth(7, 218)
        table_layout.addWidget(self.table)
        splitter.addWidget(table_panel)
        splitter.addWidget(self._build_detail_panel())
        splitter.setSizes([540, 230])
        splitter.setStretchFactor(0, 4)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter, 1)
        self._build_columns_menu()
        return page

    def _stat_card(self, parent: QHBoxLayout, title: str, initial: str, color: str) -> QLabel:
        card = QFrame()
        card.setObjectName("Card")
        card_layout = QVBoxLayout(card)
        label = QLabel(title)
        label.setObjectName("CardTitle")
        value = QLabel(initial)
        value.setObjectName("CardValue")
        value.setStyleSheet(f"color:{color}")
        card_layout.addWidget(label)
        card_layout.addWidget(value)
        parent.addWidget(card)
        return value

    def _build_detail_panel(self) -> QWidget:
        panel = QFrame()
        panel.setObjectName("Panel")
        layout = QHBoxLayout(panel)
        layout.setContentsMargins(16, 16, 16, 16)
        text_side = QVBoxLayout()
        title = QLabel("异常详情")
        title.setStyleSheet("font-size:17px;font-weight:700")
        text_side.addWidget(title)
        self.detail_meta = QLabel("选择一条记录查看详情")
        self.detail_meta.setObjectName("PageSub")
        self.detail_meta.setWordWrap(True)
        text_side.addWidget(self.detail_meta)
        self.detail_text = QTextEdit()
        self.detail_text.setReadOnly(True)
        self.detail_text.setPlaceholderText("错误摘要和 AI 分析会显示在这里")
        text_side.addWidget(self.detail_text, 1)
        layout.addLayout(text_side, 1)
        self.screenshot = QLabel("本次记录无截图")
        self.screenshot.setAlignment(Qt.AlignCenter)
        self.screenshot.setFixedWidth(360)
        self.screenshot.setMinimumHeight(150)
        self.screenshot.setCursor(Qt.PointingHandCursor)
        self.screenshot.setStyleSheet("background:#f1f5f9;color:#94a3b8;border-radius:8px")
        self.screenshot.setScaledContents(False)
        layout.addWidget(self.screenshot)
        return panel

    def _build_settings_page(self) -> QWidget:
        wrapper = QWidget()
        outer = QVBoxLayout(wrapper)
        outer.setContentsMargins(26, 22, 26, 22)
        title = QLabel("巡检设置")
        title.setObjectName("PageTitle")
        sub = QLabel("设置保存后立即重新计算下一次巡检时间")
        sub.setObjectName("PageSub")
        outer.addWidget(title)
        outer.addWidget(sub)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        content.setMaximumWidth(920)
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 16, 0, 16)
        content_layout.setSpacing(14)

        schedule = self._settings_card("巡检计划")
        form: QFormLayout = schedule.layout().itemAt(1).layout()
        time_row = QHBoxLayout()
        self.start_time = QLineEdit()
        self.start_time.setPlaceholderText("08:00")
        self.end_time = QLineEdit()
        self.end_time.setPlaceholderText("17:30")
        self.frequency = QSpinBox()
        self.frequency.setRange(1, 1440)
        self.frequency.setSuffix(" 分钟")
        time_row.addWidget(QLabel("开始"))
        time_row.addWidget(self.start_time)
        time_row.addWidget(QLabel("结束"))
        time_row.addWidget(self.end_time)
        time_row.addWidget(QLabel("频率"))
        time_row.addWidget(self.frequency)
        form.addRow("执行时段", time_row)
        self.roster = QCheckBox("按飞书排班日历判断当天是否执行（每天最多读取一次）")
        form.addRow("排班开关", self.roster)
        self.recovery_batch = QSpinBox()
        self.recovery_batch.setRange(1, 1000)
        self.recovery_batch.setValue(50)
        self.recovery_batch.setSuffix(" 条")
        self.recovery_batch.setToolTip("需补查记录不超过此数量时每轮全量；超过时每轮按此数量轮转。手动同步始终全量补查。")
        form.addRow("每轮补查数量", self.recovery_batch)
        self.loop_threshold = QSpinBox()
        self.loop_threshold.setRange(1, 1000)
        self.loop_threshold.setValue(5)
        self.loop_threshold.setSuffix(" 次")
        self.loop_threshold.setToolTip("前缀识别和名单内的循环任务连续异常达到此次数时开始报需关注异常（含第N次）；成功或其他非异常状态会打断计数。默认5次，保存后下一轮实际巡检生效，不调用AI或自动重试。")
        form.addRow("循环任务连续异常告警阈值", self.loop_threshold)
        self.loop_task_names = QTextEdit()
        self.loop_task_names.setAcceptRichText(False)
        self.loop_task_names.setFixedHeight(100)
        self.loop_task_names.setPlaceholderText("每行一个完整任务名")
        self.loop_task_names.setToolTip(
            "每行粘贴一个完整任务名，按全名匹配。加入或删除后点击保存设置。"
            "10min_ 和 20min_ 开头的任务始终自动识别。需关注列表在下一轮巡检后更新。"
        )
        form.addRow("循环任务名单", self.loop_task_names)
        content_layout.addWidget(schedule)

        safety = self._settings_card("AI 分析与重试安全")
        safety_form: QFormLayout = safety.layout().itemAt(1).layout()
        self.auto_retry = QCheckBox("允许 AI 判断后自动立即重试（默认关闭）")
        self.max_retries = QSpinBox()
        self.max_retries.setRange(1, 3)
        self.retry_timeout = QSpinBox()
        self.retry_timeout.setRange(1, 1440)
        self.retry_timeout.setSuffix(" 分钟")
        safety_form.addRow("自动重试", self.auto_retry)
        safety_form.addRow("AI自动重试上限", self.max_retries)
        safety_form.addRow("超时时间", self.retry_timeout)
        self.guard_running = QCheckBox("同名任务正在运行时禁止自动重试")
        self.guard_risk = QCheckBox("命中高风险关键词时禁止自动重试")
        self.guard_evidence = QCheckBox("AI 证据不足时禁止自动重试")
        self.guard_success = QCheckBox("近期同名任务无成功记录时禁止自动重试")
        guard_box = QVBoxLayout()
        for control in (self.guard_running, self.guard_risk, self.guard_evidence, self.guard_success):
            guard_box.addWidget(control)
        safety_form.addRow("安全条件", guard_box)
        self.blacklist = QTextEdit()
        self.blacklist.setFixedHeight(80)
        self.blacklist.setPlaceholderText("每行一个任务名")
        self.risk_words = QTextEdit()
        self.risk_words.setFixedHeight(80)
        safety_form.addRow("任务黑名单", self.blacklist)
        safety_form.addRow("高风险关键词", self.risk_words)
        self.ai_backend = QComboBox()
        self.ai_backend.addItem("本地 CLI", "cli")
        self.ai_backend.addItem("OpenAI 兼容 API", "api")
        self.ai_backend.setToolTip("选择分析后端。API 模式会把异常证据和可用截图发送到填写的服务地址。")
        safety_form.addRow("AI 后端", self.ai_backend)
        codex_row = QHBoxLayout()
        self.codex_session_button = QPushButton("初始化/更换分析会话")
        self.codex_session_hint = QLabel("使用本机 Codex CLI 的专用 exec 会话")
        self.codex_session_hint.setObjectName("PageSub")
        codex_row.addWidget(self.codex_session_button)
        codex_row.addWidget(self.codex_session_hint)
        codex_row.addStretch()
        safety_form.addRow("Codex 会话", codex_row)
        self.codex_model = QComboBox()
        self.codex_model.setEditable(True)
        self.codex_model.setInsertPolicy(QComboBox.NoInsert)
        safety_form.addRow("Codex 分析模型", self.codex_model)
        self.ai_api_base = QLineEdit()
        self.ai_api_base.setPlaceholderText("https://服务地址/v1")
        self.ai_api_base.setToolTip("填写服务商提供的 OpenAI 兼容 Base URL。")
        self.ai_api_model = QLineEdit()
        self.ai_api_model.setToolTip("填写服务商提供的模型标识。")
        self.ai_api_key = QLineEdit()
        self.ai_api_key.setEchoMode(QLineEdit.Password)
        self.ai_api_key.setMaxLength(2560)
        self.ai_api_key.setPlaceholderText("留空沿用当前地址已保存的密钥")
        self.ai_api_key.setToolTip("API Key 保存到 Windows 凭据管理器，按 Base URL 区分。")
        self.ai_test_button = QPushButton("测试连接")
        self.ai_test_button.setToolTip("用当前输入发送一条简短测试消息，无业务记录或截图。测试不会保存配置。")
        self.ai_api_fields = (
            ("Base URL", self.ai_api_base), ("API 模型", self.ai_api_model),
            ("API Key", self.ai_api_key), ("", self.ai_test_button),
        )
        for label, field in self.ai_api_fields:
            safety_form.addRow(label, field)
        self.ai_test_button.clicked.connect(self.test_ai_connection)

        def show_backend_fields():
            use_api = self.ai_backend.currentData() == "api"
            safety_form.setRowVisible(codex_row, not use_api)
            safety_form.setRowVisible(self.codex_model, not use_api)
            for _, field in self.ai_api_fields:
                safety_form.setRowVisible(field, use_api)

        self.ai_backend.currentIndexChanged.connect(show_backend_fields)
        show_backend_fields()
        content_layout.addWidget(safety)

        notice = QLabel("排期重试目前仅保留框架：不会连接 PostgreSQL，不会读取甘特图，也不会启用排期队列。")
        notice.setWordWrap(True)
        notice.setStyleSheet("background:#fff7e6;color:#92400e;border:1px solid #fde6b3;border-radius:8px;padding:12px")
        content_layout.addWidget(notice)
        self.save_button = QPushButton("保存设置")
        self.save_button.setObjectName("Primary")
        self.save_button.setFixedWidth(120)
        content_layout.addWidget(self.save_button, 0, Qt.AlignRight)
        content_layout.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        return wrapper

    def _settings_card(self, title: str) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        heading = QLabel(title)
        heading.setStyleSheet("font-size:17px;font-weight:700")
        layout.addWidget(heading)
        form = QFormLayout()
        form.setSpacing(12)
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignTop)
        layout.addLayout(form)
        return card

    def _build_columns_menu(self):
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        self.column_actions: list[QAction] = []
        for index, header in enumerate(self.headers):
            action = QAction(header, self, checkable=True, checked=True)
            action.setToolTip("显示或隐藏“" + header + "”列；保存设置后下次启动仍使用此选择。")
            action.toggled.connect(lambda visible, column=index: self.set_column_visible(column, visible))
            menu.addAction(action)
            self.column_actions.append(action)
        self.columns_button.setMenu(menu)

    def _build_tray(self):
        self.tray = QSystemTrayIcon(self)
        icon = _sentinel_icon()
        self.setWindowIcon(icon)
        self.tray.setIcon(icon)
        self.tray.setToolTip("RPA Sentinel · 异常哨兵")
        menu = QMenu()
        show = menu.addAction("打开控制台")
        pause = menu.addAction("暂停/继续巡检")
        menu.addSeparator()
        restart_action = menu.addAction("重启程序")
        restart_action.setToolTip(self.restart_button.toolTip())
        restart_action.triggered.connect(self.restart_application)
        exit_action = menu.addAction("退出程序")
        show.setToolTip("显示并激活巡检控制台窗口。")
        pause.setToolTip("暂停或继续定时巡检，不退出程序。")
        exit_action.setToolTip("停止巡检，最多等待本地保存5秒，然后结束本程序和全部后台子进程。")
        show.triggered.connect(self.restore_window)
        pause.triggered.connect(self.toggle_pause)
        exit_action.triggered.connect(self.exit_application)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self.restore_window() if reason == QSystemTrayIcon.DoubleClick else None)
        self.tray.messageClicked.connect(self.open_tray_alert)
        self.tray.show()

    def open_tray_alert(self):
        if self.exit_requested:
            return
        self.start_hidden = False
        self.restore_window()
        if not self.tray_target:
            return
        self.monitor_nav.click()
        self.view_buttons["attention"].setChecked(True)
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        for column in self.column_filters:
            self.filter_header.set_filter_active(column, False)
        self.column_filters.clear()
        self.record_generation += 1
        self.current_view = "attention"
        self.history_has_more = False
        self.history_before = ""
        if self.tray_since and self.tray_since < datetime.now() - timedelta(days=6):
            self.history_before = self.tray_since.date().isoformat()
        self.tray_focus = self.tray_target
        self.refresh_records()

    def _apply_tooltips(self):
        explanations = {
            "monitor_nav": "打开运行看板，查看异常、运行记录和处理状态。",
            "settings_nav": "打开巡检设置；修改后点击保存设置才会生效。",
            "pause_button": "暂停或继续定时巡检；暂停不会退出程序，也不影响手动同步。",
            "scan_button": "立即执行一轮巡检：读取新运行记录、跟踪运行中和等待调度任务至最终状态、补查未处理需关注异常，并执行符合规则的AI分析。",
            "search": "按任务、执行机器人或错误摘要搜索已加载记录；更早的记录需先向下滚动加载。右侧叉号清空搜索。",
            "columns_button": "勾选要显示的列，取消勾选隐藏该列；点击保存设置可保留列设置。",
            "recycle_button": "查看已移入回收站的异常，并可恢复选中记录；回收站记录不参与补查。",
            "start_time": "每天巡检开始时间，使用24小时制HH:mm，例如08:00；保存后生效。",
            "end_time": "每天巡检结束时间，使用24小时制HH:mm，例如17:30；结束后停止定时巡检。",
            "frequency": "定时巡检间隔，单位为分钟；保存后重新计算下次巡检时间。",
            "roster": "启用后按飞书排班判断当天是否巡检，每天最多读取一次；关闭后每天按设定时段巡检。",
            "auto_retry": "允许AI分析后自动重试，仅在所有安全条件通过时执行；默认关闭，循环任务和AI失败时禁止自动重试。",
            "max_retries": "同一明确重试链允许的最大AI自动重试次数；手动重试不计入、不受此上限限制，仍需每次风险确认。达到AI上限后转人工处理。",
            "retry_timeout": "自动重试策略的超时设置，单位为分钟；当前不会据此自动停止影刀任务。",
            "guard_running": "启用后，同名任务正在运行时禁止自动重试，避免重复执行和排队冲突。",
            "guard_risk": "启用后，任务名称或错误备注命中下方高风险关键词时禁止自动重试。",
            "guard_evidence": "启用后，AI判断证据不足时禁止自动重试，保留人工判断。",
            "guard_success": "启用后，同名任务最近3条执行记录中没有成功记录时禁止自动重试。",
            "blacklist": "每行填写一个任务名；匹配黑名单的任务禁止自动重试，不影响异常展示和人工处理。",
            "risk_words": "每行填写一个高风险关键词；启用关键词保护后，命中的任务禁止自动重试。",
            "codex_session_button": "创建并验证新的专用Codex分析会话，成功后替换原会话ID；会发送脱敏测试请求，使用已保存的模型。仅切换模型无需更换会话。",
            "codex_model": "选择Codex分析模型，也可输入完整模型标识。候选来自本机Codex缓存，当前配置始终保留；保存后下一次分析和会话初始化使用新模型，运行中的分析保持原模型。缓存不保证当前账号可用。",
            "save_button": "保存巡检、补查、安全和显示设置，并将所选模型写入本机.env；随后重新计算巡检时间。",
            "detail_text": "显示选中记录的原错误、AI分析和解决依据；只读，可选择复制文字。",
            "screenshot": "点击打开原始异常截图；在大图中滚轮缩放、拖动查看。无截图时不打开预览。",
        }
        for name, explanation in explanations.items():
            getattr(self, name).setToolTip(explanation)
        if self.codex_model.lineEdit():
            self.codex_model.lineEdit().setToolTip(explanations["codex_model"])
        for field in (self.frequency, self.recovery_batch, self.loop_threshold, self.max_retries, self.retry_timeout):
            field.lineEdit().setToolTip(field.toolTip())
        for key, button in self.view_buttons.items():
            button.setToolTip({"attention": "查看符合关注规则的异常，已解决记录继续灰色保留。", "errors": "查看全部已保存异常，包括未达到关注阈值的循环异常。", "all": "查看全部运行记录，包括运行、等待、成功、停止和异常。"}[key] + "首屏最近7天，向下滚动加载历史。")
        self.table.setToolTip("选择一行查看详情；双击任务名称复制；右键异常可分析、重试或放入回收站。搜索、筛选仅覆盖已加载记录。")
        for button in self.table.findChildren(QAbstractButton):
            if button.objectName() == "qt_tableview_cornerbutton":
                button.setToolTip("表格选择区域；当前使用单行选择，请点击具体记录查看详情或进行处理。")
        self.filter_header.setToolTip("点击列标题右侧筛选标记，选择该列的值；选择全部取消该列筛选。")
        for button in self.search.findChildren(QToolButton):
            button.setToolTip("清空搜索文字，显示当前筛选条件下已加载的记录。")

    def _bind(self):
        self.monitor_nav.clicked.connect(lambda: self.pages.setCurrentIndex(0))
        self.settings_nav.clicked.connect(lambda: self.pages.setCurrentIndex(1))
        self.statistics_nav.clicked.connect(lambda: (self.pages.setCurrentIndex(2), self.statistics_page.reload()))
        self.statistics_rules_nav.clicked.connect(lambda: (self.pages.setCurrentIndex(3), self.statistics_rules_page.reload()))
        self.timeout_nav.clicked.connect(lambda: (self.pages.setCurrentWidget(self.timeout_page),
                                                  self.timeout_page.activate()))
        for key, button in self.view_buttons.items():
            button.clicked.connect(lambda checked=False, view=key: self.change_view(view))
        self.search.textChanged.connect(self.render_rows)
        self.refresh_button.clicked.connect(lambda: self.refresh_records())
        self.sync_button.clicked.connect(self.manual_sync)
        self.sync_login_button.clicked.connect(self.connect_sync_console)
        self.ignore_loops_button.clicked.connect(self.ignore_pending_loops)
        self.scan_button.clicked.connect(self.manual_scan)
        self.recycle_button.clicked.connect(self.open_recycle)
        self.table.itemSelectionChanged.connect(self.show_selected)
        self.table.verticalScrollBar().valueChanged.connect(self.maybe_load_history)
        self.table.viewport().installEventFilter(self)
        self.table.cellDoubleClicked.connect(self.cell_double_clicked)
        self.table.customContextMenuRequested.connect(self.table_context_menu)
        self.filter_header.filter_requested.connect(self.open_column_filter)
        self.screenshot.mousePressEvent = lambda event: self.open_screenshot() if event.button() == Qt.LeftButton else None
        self.save_button.clicked.connect(self.save_settings)
        self.codex_session_button.clicked.connect(self.initialize_codex_session)
        self.pause_button.clicked.connect(self.toggle_pause)
        self.exit_button.clicked.connect(self.exit_application)
        self.restart_button.clicked.connect(self.restart_application)
        QShortcut(QKeySequence.Refresh, self, activated=self.refresh_records)

    def run_cli(self, arguments: list[str], on_success, label: str, on_error=None, *, stdin_payload=None):
        if self.exit_requested and arguments[0] != "handle":
            return
        self.busy_count += 1
        thread = QThread(self)
        worker = CliWorker(arguments) if stdin_payload is None else CliWorker(arguments, stdin_payload)
        if self.exit_requested:
            worker.request_stop(max(0, self.exit_deadline - time.monotonic()))
        worker.moveToThread(thread)

        def finish(payload):
            if not self.exit_requested or arguments[0] == "handle":
                on_success(payload)

        def fail(message):
            if self.exit_requested and arguments[0] != "handle":
                return
            if on_error:
                on_error(message)
            else:
                QMessageBox.warning(self, f"{label}失败", message)

        handler = CommandHandler(finish, fail, self)
        pair = (thread, worker, handler)
        self.workers.add(pair)
        thread.started.connect(worker.run)

        worker.finished.connect(handler.succeeded)
        worker.failed.connect(handler.failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(handler.deleteLater)
        thread.finished.connect(lambda: self._worker_done(pair))
        thread.start()

    def _worker_done(self, pair):
        self.workers.discard(pair)
        self.busy_count = max(0, self.busy_count - 1)
        if not self.busy_count:
            self.update_side_status()
        if self.exit_requested and not self.workers:
            self._finish_exit_when_idle()

    def settings_loaded(self, settings: dict):
        self.settings = settings
        self.codex_model.clear()
        self.codex_model.addItems(settings.get("codex_models") or [settings.get("codex_model", "gpt-5.6-luna")])
        self.codex_model.setCurrentText(settings.get("codex_model", "gpt-5.6-luna"))
        self.ai_backend.setCurrentIndex(max(0, self.ai_backend.findData(settings.get("ai_backend", "cli"))))
        self.ai_api_base.setText(settings.get("ai_api_base_url", ""))
        self.ai_api_model.setText(settings.get("ai_api_model", ""))
        self.ai_api_key.clear()
        self.codex_session_hint.setText("专用 exec 会话 · 当前模型：" + self.codex_model.currentText())
        self.start_time.setText(text(settings.get("start_time", "08:00")))
        self.end_time.setText(text(settings.get("end_time", "17:30")))
        self.frequency.setValue(int(settings.get("frequency_minutes", 10)))
        self.recovery_batch.setValue(int(settings.get("recovery_batch_size", 50)))
        self.loop_threshold.setValue(int(settings.get("loop_error_threshold", 5)))
        self.loop_task_names.setPlainText("\n".join(settings.get("loop_task_names", [])))
        self.roster.setChecked(bool(settings.get("read_roster", True)))
        self.auto_retry.setChecked(bool(settings.get("ai_auto_retry", False)))
        self.max_retries.setValue(int(settings.get("max_auto_retries", 2)))
        self.retry_timeout.setValue(int(settings.get("retry_timeout_minutes", 45)))
        self.guard_running.setChecked(bool(settings.get("block_if_same_task_running", True)))
        self.guard_risk.setChecked(bool(settings.get("block_high_risk_keywords", True)))
        self.guard_evidence.setChecked(bool(settings.get("block_if_evidence_insufficient", True)))
        self.guard_success.setChecked(bool(settings.get("require_recent_success", True)))
        self.blacklist.setPlainText("\n".join(settings.get("retry_blacklist", [])))
        self.risk_words.setPlainText("\n".join(settings.get("retry_block_keywords", [])))
        hidden = set(settings.get("hidden_columns", []))
        for index, action in enumerate(self.column_actions):
            action.setChecked(self.headers[index] not in hidden)
        self.reset_next_due()
        self.update_side_status()
        self.load_monitor_status()
        self.refresh_records()

    def update_side_status(self):
        paused = bool(self.settings.get("paused"))
        self.side_status.setText("● 巡检已暂停" if paused else "● 后台巡检运行中")
        self.pause_button.setText("继续巡检" if paused else "暂停巡检")

    def reset_next_due(self):
        if self.settings.get("paused"):
            self.next_due = None
            self.next_run.setText("下次巡检  已暂停")
            return
        self.next_due = calculate_next_due(datetime.now(), self.settings)
        self.update_schedule_labels()

    def update_schedule_labels(self):
        if self.settings.get("paused"):
            self.next_run.setText("下次巡检  已暂停")
        elif self.scan_in_progress:
            self.next_run.setText("下次巡检  当前巡检进行中…")
        elif not self.next_due:
            self.next_run.setText("下次巡检  设置无效")
        else:
            seconds = max(0, int((self.next_due - datetime.now()).total_seconds()))
            if seconds <= 0:
                remaining = "即将开始"
            elif seconds < 3600:
                remaining = f"{seconds // 60:02d}:{seconds % 60:02d}"
            else:
                remaining = f"{seconds // 3600:02d}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"
            self.next_run.setText(f"下次巡检  {self.next_due:%m-%d %H:%M} · {remaining}")
        self.last_run.setText("上次巡检  " + (self.last_scan_at.strftime("%m-%d %H:%M:%S") if self.last_scan_at else "暂无记录"))

    def load_monitor_status(self):
        self.run_cli(["status"], self.monitor_status_loaded, "读取巡检状态", lambda _: None)

    def monitor_status_loaded(self, payload: dict):
        self.last_scan_at = parse_local_time(payload.get("state", {}).get("lastScanAt", ""))
        self.update_schedule_labels()

    def refresh_records(self, preserve_job_uuid: str = ""):
        if self.exit_requested:
            return
        if self.refresh_in_progress or self.history_loading or self.handling_updates.has_work() or self.bulk_loop_in_progress:
            self.refresh_requested = True
            if preserve_job_uuid:
                self.refresh_requested_job_uuid = preserve_job_uuid
            return
        current = self.selected_row()
        self.restore_job_uuid = preserve_job_uuid or (current.get("job_uuid", "") if current else "")
        self.restore_scroll_value = self.table.verticalScrollBar().value()
        self.refresh_in_progress = True
        self.refresh_button.setEnabled(False)
        self.refresh_button.setText("刷新中…")
        self.subtitle.setText("正在刷新数据…")
        self.record_generation += 1
        view, revision, generation = self.current_view, self.handling_revision, self.record_generation
        self.run_cli(
            ["data", "--view", view, "--recent-days", "7", *(["--since", self.history_before] if self.history_before else [])],
            lambda records: self.records_loaded(records, view, revision, generation),
            "刷新数据", self.data_error,
        )

    def eventFilter(self, watched, event):
        if hasattr(self, "table") and watched == self.table.viewport() and event.type() == QEvent.Wheel and event.angleDelta().y() < 0:
            QTimer.singleShot(0, lambda: self.maybe_load_history(self.table.verticalScrollBar().value()))
        return super().eventFilter(watched, event)

    def maybe_load_history(self, value=None):
        bar = self.table.verticalScrollBar()
        if self.exit_requested or self.rendering_rows or self.history_loading or self.refresh_in_progress or self.handling_updates.has_work():
            return
        if not self.history_has_more or value is None or value < bar.maximum() - 2:
            return
        self.history_loading = True
        view, revision, before, generation = self.current_view, self.handling_revision, self.history_before, self.record_generation
        self.run_cli(["data", "--view", view, "--recent-days", "7", "--before", before],
            lambda result: self.history_loaded(result, view, revision, generation), "加载更早记录", self.history_failed)

    def history_failed(self, message):
        self.history_loading = False
        self.finish_refresh()
        self.subtitle.setText("更早记录读取失败，可再次滚动重试：" + message)

    def history_loaded(self, result, view, revision, generation=None):
        self.history_loading = False
        if self.exit_requested or view != self.current_view or revision != self.handling_revision or (generation is not None and generation != self.record_generation) or self.handling_updates.has_work():
            self.finish_refresh()
            return
        self.history_before = result["nextBefore"]
        self.history_has_more = result["hasMore"]
        added = []
        for raw in result["rows"]:
            row = display_row(raw, view != "all")
            if row["job_uuid"] not in self.row_by_id:
                self.rows.append(row)
                self.row_by_id[row["job_uuid"]] = row
                added.append(row)
        term = self.search.text().strip().lower()
        visible = [row for row in added if (not term or term in (row["task_name"] + " " + row["robot"] + " " + row["summary"]).lower())
                   and all(self._column_value(row, column) == val for column, val in self.column_filters.items())]
        scroll = self.table.verticalScrollBar().value()
        self.rendering_rows = True
        self.table.setUpdatesEnabled(False)
        self.table.blockSignals(True)
        self._append_table_rows(visible)
        self.table.blockSignals(False)
        self.table.setUpdatesEnabled(True)
        self.rendering_rows = False
        self.table.verticalScrollBar().setValue(scroll)
        self.total_value.setText(str(self.table.rowCount()))
        self.update_cards()
        self.subtitle.setText(f"已加载 {len(self.rows)} 条记录 · 向下滚动加载更早记录" if self.history_has_more else f"已加载 {len(self.rows)} 条记录 · 已无更早记录")
        if self.refresh_requested:
            self.finish_refresh()
        elif not visible and self.history_has_more:
            QTimer.singleShot(0, lambda: self.maybe_load_history(self.table.verticalScrollBar().value()))

    def data_error(self, message: str):
        self.finish_refresh()
        self.subtitle.setText("读取失败：" + message)

    def records_loaded(self, records, view=None, revision=None, generation=None):
        # A read started before a click must not replace newer handling states.
        if (view is not None and view != self.current_view) or (
            revision is not None and revision != self.handling_revision
        ) or (generation is not None and generation != self.record_generation) or self.handling_updates.has_work():
            self.refresh_requested = True
            self.finish_refresh()
            return
        try:
            wrapped = self.current_view != "all"
            if isinstance(records, dict):
                self.history_before = records["nextBefore"]
                self.history_has_more = records["hasMore"]
                records = records["rows"]
            self.rows = [display_row(row, wrapped) for row in records]
            self.row_by_id = {row["job_uuid"]: row for row in self.rows}
            if self.tray_focus and self.current_view == "attention":
                self.restore_job_uuid, self.tray_focus = self.tray_focus, ""
                self.restore_scroll_value = None
            self.render_rows()
        finally:
            self.finish_refresh()
        self.subtitle.setText(f"已加载 {len(self.rows)} 条记录 · 向下滚动加载更早记录" if self.history_has_more else f"已加载 {len(self.rows)} 条记录 · 已无更早记录")
        self.update_cards()
        if self.last_sync_summary:
            self.subtitle.setText(self.subtitle.text() + " · " + self.last_sync_summary)
        self.update_handling_history_actions()

    def finish_refresh(self):
        self.refresh_in_progress = False
        self.update_handling_history_actions()
        self.refresh_button.setEnabled(True)
        self.refresh_button.setText("刷新")
        if self.refresh_requested and not self.handling_updates.has_work():
            self.refresh_requested = False
            preserve_job_uuid = self.refresh_requested_job_uuid
            self.refresh_requested_job_uuid = ""
            QTimer.singleShot(0, lambda job_uuid=preserve_job_uuid: self.refresh_records(job_uuid))

    def render_rows(self):
        if not hasattr(self, "table"):
            return
        term = self.search.text().strip().lower()
        filtered = [
            row for row in self.rows
            if (not term or term in (row["task_name"] + " " + row["robot"] + " " + row["summary"]).lower())
            and all(self._column_value(row, column) == value for column, value in self.column_filters.items())
        ]
        self.table.setSortingEnabled(False)
        self.table.setUpdatesEnabled(False)
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.visible_row_by_id.clear()
        selected_job_uuid = self.restore_job_uuid
        scroll_value = self.restore_scroll_value
        self._append_table_rows(filtered)
        self.table.blockSignals(False)
        self.table.setUpdatesEnabled(True)
        self.total_value.setText(str(len(filtered)))
        restored = self.select_job(selected_job_uuid) if selected_job_uuid else False
        if scroll_value is not None:
            QTimer.singleShot(0, lambda value=scroll_value: self.restore_scroll(value))
        self.restore_job_uuid = ""
        self.restore_scroll_value = None
        if not restored:
            self.detail_meta.setText("选择一条记录查看详情")
            self.detail_text.clear()
            self.set_screenshot("")

    def restore_scroll(self, value):
        bar = self.table.verticalScrollBar()
        bar.blockSignals(True)
        bar.setValue(value)
        bar.blockSignals(False)

    def _append_table_rows(self, rows):
        values = ("trigger_time", "task_name", "robot", "status", "consecutive", "ai_result", "summary")
        for row in rows:
            index = self.table.rowCount()
            self.visible_row_by_id[row["job_uuid"]] = index
            self.table.insertRow(index)
            for column, key in enumerate(values):
                item = QTableWidgetItem(text(row[key]))
                item.setToolTip(text(row[key]) or "未记录")
                if column == 0:
                    item.setData(Qt.UserRole, row["job_uuid"])
                if row["handling"] in ("resolved", "ignored"):
                    item.setForeground(QColor("#94a3b8"))
                    item.setBackground(QColor("#f1f5f9" if row["handling"] == "resolved" else "#fffbeb"))
                elif key == "status" and row[key] == "异常":
                    item.setForeground(QColor("#dc2626"))
                    item.setFont(QFont(item.font().family(), item.font().pointSize(), QFont.DemiBold))
                self.table.setItem(index, column, item)
            handling_item = QTableWidgetItem(self._handling_label(row["handling"]))
            handling_item.setToolTip(self._handling_label(row["handling"]))
            self.table.setItem(index, 7, handling_item)
            if row["wrapped"]:
                self.table.setCellWidget(index, 7, self._handling_buttons(row))

    def _handling_label(self, value: str) -> str:
        return {"resolved": "已解决", "ignored": "无需处理", "pending": "待处理", "": "—"}.get(value, value)

    def _column_value(self, row: dict, column: int) -> str:
        if column == 0:
            return row["trigger_time"][:10] or "未记录"
        keys = {1: "task_name", 2: "robot", 3: "status", 4: "consecutive", 5: "ai_result", 6: "summary"}
        if column == 7:
            return self._handling_label(row["handling"])
        return text(row.get(keys.get(column, ""))) or "未记录"

    def _handling_buttons(self, row: dict) -> QWidget:
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(3, 2, 3, 2)
        layout.setSpacing(4)
        resolved = QPushButton("已解决")
        ignored = QPushButton("无需处理")
        retry = QPushButton("重试")
        resolved.setObjectName("ResolveAction")
        ignored.setObjectName("IgnoreAction")
        retry.setObjectName("RowAction")
        for button in (resolved, ignored, retry):
            button.setCheckable(True)
            button.setFixedHeight(28)
            button.setToolTip("标为已解决，保留原异常并灰色显示；再次点击恢复待处理。" if button is resolved else "标为无需处理，保留记录并停止自动补查；再次点击恢复待处理。")
        retry.setCheckable(False)
        retry.setToolTip("向影刀提交立即重试，需要本次风险确认；成功提交不等于运行完成，后续由巡检或同步确认结果。")
        displayed = self.handling_updates.displayed_value(row["job_uuid"], row["handling"])
        resolved.setChecked(displayed == "resolved")
        ignored.setChecked(displayed == "ignored")
        resolved.clicked.connect(
            lambda checked, job=row["job_uuid"]: self.set_handling_status(job, "resolved" if checked else "pending")
        )
        ignored.clicked.connect(
            lambda checked, job=row["job_uuid"]: self.set_handling_status(job, "ignored" if checked else "pending")
        )
        retry.clicked.connect(lambda checked=False, job=row["job_uuid"]: self.retry_row(job))
        layout.addWidget(resolved)
        layout.addWidget(ignored)
        layout.addWidget(retry)
        return container

    def open_column_filter(self, column: int, position: QPoint):
        values = sorted({self._column_value(row, column) for row in self.rows}, reverse=column == 0)
        menu = QMenu(self)
        all_action = menu.addAction("全部")
        all_action.setToolTip("取消本列筛选，保留其他列筛选和搜索条件。")
        all_action.setCheckable(True)
        all_action.setChecked(column not in self.column_filters)
        all_action.triggered.connect(lambda: self.apply_column_filter(column, None))
        menu.addSeparator()
        current = self.column_filters.get(column)
        for value in values:
            label = value if len(value) <= 48 else value[:45] + "…"
            action = menu.addAction(label)
            action.setToolTip("只显示本列为“" + value + "”的已加载记录。")
            action.setCheckable(True)
            action.setChecked(value == current)
            action.triggered.connect(lambda checked=False, selected=value: self.apply_column_filter(column, selected))
        menu.exec(position)

    def apply_column_filter(self, column: int, value: str | None):
        if value is None:
            self.column_filters.pop(column, None)
        else:
            self.column_filters[column] = value
        self.filter_header.set_filter_active(column, value is not None)
        self.render_rows()

    def update_cards(self):
        attention = sum(1 for row in self.rows if row["wrapped"] and row["handling"] == "pending" and row["raw"].get("needsAttention"))
        errors = sum(1 for row in self.rows if row["status"] == "异常")
        running = sum(1 for row in self.rows if row["status"] == "运行中")
        self.attention_value.setText(str(attention if self.current_view != "all" else "—"))
        self.error_value.setText(str(errors))
        self.running_value.setText(str(running))

    def selected_row(self) -> dict | None:
        index = self.table.currentRow()
        if index < 0 or not self.table.item(index, 0):
            return None
        return self.row_by_id.get(self.table.item(index, 0).data(Qt.UserRole))

    def select_job(self, job_uuid: str, update_details: bool = True) -> bool:
        if not job_uuid:
            return False
        current = self.selected_row()
        if current and current.get("job_uuid") == job_uuid:
            return True
        index = self.visible_row_by_id.get(job_uuid)
        if index is None:
            return False
        if not update_details:
            self.table.blockSignals(True)
        self.table.selectRow(index)
        if not update_details:
            self.table.blockSignals(False)
            self.details_timer.start()
        return True

    def show_selected(self):
        self.details_timer.stop()
        if self.exit_requested:
            return
        row = self.selected_row()
        if not row:
            return
        self.detail_meta.setText(
            f"{row['task_name']}\n{row['trigger_time']} · {row['robot'] or '未记录执行机器人'} · {row['status']}"
        )
        analysis_text = json.dumps(row["analysis"], ensure_ascii=False, indent=2) if row["analysis"] else "暂无 AI 分析"
        summary = row["summary"] or "本次记录没有错误摘要"
        resolution = row["raw"].get("resolution") or {}
        resolution_text = ""
        if resolution:
            resolution_text = (
                f"\n\n处理依据\n{resolution.get('reason', '')}"
                f"\n成功执行 ID：{resolution.get('successJobUuid', '')}"
                f"\n完成时间：{resolution.get('completedAt', '')}"
                f"\n确认时间：{resolution.get('confirmedAt', '')}"
            )
        self.detail_text.setPlainText(f"错误摘要\n{summary}\n\nAI 分析\n{analysis_text}{resolution_text}")
        self.set_screenshot(row["screenshot"])

    def set_screenshot(self, path: str):
        self.current_screenshot = path if path and Path(path).exists() else ""
        if not self.current_screenshot:
            self.screenshot.setPixmap(QPixmap())
            self.screenshot.setText("本次记录无截图")
            return
        pixmap = QPixmap(self.current_screenshot)
        self.screenshot.setText("")
        self.screenshot.setPixmap(pixmap.scaled(360, 210, Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def change_view(self, view: str):
        self.tray_focus = ""
        self.record_generation += 1
        self.history_before = ""
        self.history_has_more = False
        self.current_view = view
        self.refresh_records()

    def ignore_pending_loops(self):
        if self.exit_requested or self.bulk_loop_in_progress:
            return
        if self.handling_updates.has_work():
            self.subtitle.setText("处理方式正在保存，请保存完成后再批量操作")
            return
        self.bulk_loop_in_progress = True
        self.ignore_loops_button.setEnabled(False)
        self.table.setEnabled(False)
        self.update_handling_history_actions()

        def finish(message):
            self.bulk_loop_in_progress = False
            self.ignore_loops_button.setEnabled(not self.exit_requested)
            self.table.setEnabled(True)
            self.update_handling_history_actions()
            self.subtitle.setText(message)

        def failed(message):
            finish("批量设置未完成：" + message)
            self.refresh_records()

        def applied(result):
            finish(f"已将 {result.get('changed', 0)} 条循环异常设为无需处理")
            self.handling_revision += 1
            # Batch writes have independent versions. Refresh invalidates stale
            # single-row undo steps without guessing their new versions.
            self.refresh_records()

        def preview(result):
            if self.exit_requested:
                finish("正在退出")
                return
            count = result.get("count", 0)
            if not count:
                finish("没有待处理的循环任务异常")
                return
            answer = QMessageBox.question(self, "批量设置循环异常", f"将全部 {count} 条待处理循环异常设为无需处理？\n\n范围包含未加载的历史和未达关注阈值的循环异常；跳过已解决、已忽略和回收站记录。\n记录保留，不停止或重试影刀任务。本次批量操作不进入单条撤销历史。", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                finish("已取消批量设置")
                return
            self.run_cli(["ignore-loops", "--expected", result["revision"]], applied, "批量设置循环异常", failed)

        self.run_cli(["ignore-loops"], preview, "核对循环异常数量", failed)

    def connect_sync_console(self):
        self.timeout_nav.click()
        self.timeout_page.connect_browser(allow_renewal=False)

    def manual_sync(self):
        if self.exit_requested or self.sync_in_progress or self.scan_in_progress:
            return
        self.sync_in_progress = True
        self.sync_button.setEnabled(False)
        self.sync_button.setText("同步中…")
        self.scan_button.setEnabled(False)
        token = self.timeout_page.cache.get()
        self.subtitle.setText("正在全量补查待处理异常，如有巡检正在运行会先等待…")

        def restore_buttons():
            self.sync_in_progress = False
            self.sync_button.setEnabled(True)
            self.sync_button.setText("同步")
            self.scan_button.setEnabled(True)

        def show_result(summary):
            self.last_sync_summary = summary
            self.subtitle.setText(summary)
            self.sync_button.setToolTip(self.sync_button.toolTip().split("\n上次同步：")[0] + "\n上次同步：" + self.last_sync_summary)
            self.refresh_records()

        def complete(result):
            restore_buttons()
            if result.get("skipped") == "execution_sync_busy":
                show_result("同步未开始：等待巡检超时")
                return
            stats = result.get("recoverySync", {})
            summary = f"补查 {stats.get('eligible', 0)} 条，已解决 {stats.get('resolved', 0)} 条，查询失败 {stats.get('queryFailed', 0)} 条"
            console = result.get("consoleRetrySync", {})
            state = console.get("state")
            if state == "not_connected":
                summary += " · 可连接影刀补查控制台重试关联"
            elif state:
                summary += f" · 控制台重试关联确认解决 {console.get('resolved', 0)} 条"
                if state == "expired":
                    if self.timeout_page.cache.get() == token:
                        # A board check must not cancel an independent history scan.
                        self.timeout_page.cache.clear()
                    summary += "，本次控制台请求未通过认证"
                elif state in ("limited", "partial") or console.get("queryFailed"):
                    summary += "，部分关联或执行状态未能核实"
            terminal = result.get("terminalSync", {})
            if terminal.get("ok") is False:
                summary += " · 附带终态复核未完成"
            else:
                summary += f" · 终态复核查询 {terminal.get('queried', 0)}，状态更新 {terminal.get('changed', 0)}，失败 {terminal.get('queryFailed', 0)}，待后续批次 {terminal.get('deferred', 0)}"
                if terminal.get("checkpointSaved") is False:
                    summary += " · 终态复核进度暂未保存"
            if terminal.get("diagnosticId"):
                summary += f"（诊断编号 {terminal['diagnosticId']}）"
            show_result(summary)

        def failed(message):
            restore_buttons()
            show_result("同步未完整完成：" + message)

        if token:
            self.run_cli(["sync", "--console-stdin"], complete, "全量同步", failed, stdin_payload=token)
        else:
            self.run_cli(["sync"], complete, "全量同步", failed)

    def manual_scan(self):
        if self.exit_requested or self.scan_in_progress or self.sync_in_progress:
            return
        self.scan_button.setEnabled(False)
        self.sync_button.setEnabled(False)
        self.scan_in_progress = True
        self.update_schedule_labels()

        def complete(result):
            self.scan_button.setEnabled(True)
            self.sync_button.setEnabled(True)
            self.scan_in_progress = False
            self.last_scan_at = parse_local_time(result.get("updatedAt", "")) or datetime.now()
            self.update_schedule_labels()
            self.subtitle.setText(f"巡检完成：读取 {result.get('fetched', 0)} 条，需关注 {result.get('attention', 0)} 条")
            self.show_scan_alerts(result)
            self.refresh_records()
            self.reset_next_due()

        self.run_cli(["scan", "--force"], complete, "立即巡检", lambda message: self.scan_failed(message))

    def scan_failed(self, message: str):
        self.sync_button.setEnabled(True)
        self.scan_button.setEnabled(True)
        self.scan_in_progress = False
        self.update_schedule_labels()
        QMessageBox.critical(self, "巡检失败", message)

    def analyze_selected(self):
        row = self.selected_row()
        if not row:
            return
        self.run_cli(["analyze", "--job", row["job_uuid"]], lambda _: self.refresh_records(), "AI 分析")

    def retry_selected(self):
        row = self.selected_row()
        if not row:
            return
        answer = QMessageBox.warning(
            self,
            "重试风险确认",
            f"立即重试会直接调用影刀重试接口。若机器已有任务，可能导致等待或超时。\n\n确认重试：{row['task_name']}？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return

        def complete(result):
            self._drop_tray_alert(row["job_uuid"])
            QMessageBox.information(self, "重试已提交", "手动重试请求已受理，运行结果由后续巡检或同步确认。")

        self.run_cli(["retry", "--job", row["job_uuid"]], complete, "手动重试")

    def retry_row(self, job_uuid: str):
        if self.select_job(job_uuid):
            self.retry_selected()

    def set_handling_status(self, job_uuid: str, value: str):
        if self.bulk_loop_in_progress:
            if job_uuid in self.row_by_id:
                self._update_handling_row(self.row_by_id[job_uuid])
            return
        if job_uuid not in self.row_by_id or value not in ("pending", "resolved", "ignored"):
            return
        self.select_job(job_uuid, update_details=False)
        self.handling_redo.clear()
        self.handling_revision += 1
        self.handling_updates.enqueue(job_uuid, value)
        self._update_handling_row(self.row_by_id[job_uuid])
        self.update_handling_history_actions()
        self.subtitle.setText("处理状态等待保存…")
        self._start_next_handling_update()

    def _start_next_handling_update(self):
        item = self.handling_updates.take_next()
        if not item:
            return
        job_uuid, value = item
        arguments = ["handle", "--job", job_uuid, "--value", value]
        if self.handling_history_active:
            direction, entry = self.handling_history_active
            arguments += ["--expected", entry["after"] if direction == "undo" else entry["before"],
                          "--expected-updated-at", entry["version"]]
        self.run_cli(
            arguments,
            lambda payload: self._finish_handling_update("", item, payload),
            "更新处理方式",
            lambda message: self._finish_handling_update(message, item),
        )

    def _finish_handling_update(self, error: str, expected=None, payload=None):
        active = self.handling_updates.active
        if expected is not None and expected != active:
            return
        row = None
        if active:
            job_uuid, value = active
            row = self.row_by_id.get(job_uuid)
            if row:
                if not error:
                    previous = (payload or {}).get("previousHandlingStatus", row["handling"])
                    version = str((payload or {}).get("handlingUpdatedAt") or "")
                    if self.handling_history_active:
                        direction, entry = self.handling_history_active
                        source, destination = (self.handling_undo, self.handling_redo) if direction == "undo" else (self.handling_redo, self.handling_undo)
                        if source and source[-1] is entry:
                            source.pop()
                            destination.append(entry)
                    elif previous != value:
                        self.handling_undo.append({"job": job_uuid, "before": previous, "after": value, "version": version})
                        self.handling_undo = self.handling_undo[-100:]
                        self.handling_redo.clear()
                    for stack in (self.handling_undo, self.handling_redo):
                        for entry in reversed(stack):
                            if entry["job"] == job_uuid:
                                entry["version"] = version
                                break
                    row["handling"] = value
                    row["resolved"] = value == "resolved"
                    row["raw"]["handlingStatus"] = value
                    row["raw"]["resolved"] = row["resolved"]
                    row["raw"]["handlingUpdatedAt"] = version
        self.handling_history_active = None
        self.handling_updates.complete()
        self.update_handling_history_actions()
        if row:
            self._update_handling_row(row)
        if error and not self.exit_requested:
            QMessageBox.warning(self, "更新处理方式失败", error)
        if self.handling_updates.pending:
            QTimer.singleShot(0, self._start_next_handling_update)
            return
        self.update_cards()
        self.subtitle.setText("处理状态保存失败" if error else "处理状态已保存")
        if 7 in self.column_filters:
            current = self.selected_row()
            self.restore_job_uuid = current["job_uuid"] if current else ""
            self.restore_scroll_value = self.table.verticalScrollBar().value()
            self.render_rows()
        if self.refresh_requested:
            job_uuid = self.refresh_requested_job_uuid
            self.refresh_requested = False
            self.refresh_requested_job_uuid = ""
            self.refresh_records(job_uuid)

    def update_handling_history_actions(self):
        for action, stack, label, shortcut in ((self.undo_action, self.handling_undo, "撤销", "Ctrl+Z"),
                                               (self.redo_action, self.handling_redo, "重做", "Ctrl+Y / Ctrl+Shift+Z")):
            enabled = False
            detail = "本次打开控制台后尚无可恢复的处理操作。"
            if stack:
                entry = stack[-1]
                row = self.row_by_id.get(entry["job"])
                expected = entry["after"] if action is self.undo_action else entry["before"]
                enabled = bool(row and row["wrapped"] and row["handling"] == expected and str(row["raw"].get("handlingUpdatedAt") or "") == entry["version"])
                detail = f"恢复记录 {entry['job']} 的上一处理方式；记录不在已加载列表或已被更新时不可操作。"
            if self.handling_updates.has_work():
                enabled = False
                detail = "正在保存处理方式，保存完成后可操作。"
            action.setEnabled(enabled and not self.exit_requested and not self.bulk_loop_in_progress)
            action.setToolTip(f"{label}处理方式（{shortcut}）。{detail}仅修改本地处理方式，不撤销影刀任务或重试。")

    def replay_handling(self, direction: str):
        self.update_handling_history_actions()
        action = self.undo_action if direction == "undo" else self.redo_action
        if not action.isEnabled():
            return
        entry = (self.handling_undo if direction == "undo" else self.handling_redo)[-1]
        self.handling_history_active = (direction, entry)
        self.handling_revision += 1
        self.select_job(entry["job"], update_details=False)
        self.handling_updates.enqueue(entry["job"], entry["before"] if direction == "undo" else entry["after"])
        self._update_handling_row(self.row_by_id[entry["job"]])
        self.update_handling_history_actions()
        self._start_next_handling_update()

    def _update_handling_row(self, row: dict):
        """Update the saved row without replacing controls, selection or details."""
        index = self.visible_row_by_id.get(row["job_uuid"])
        if index is None:
            return
        for column in range(7):
            item = self.table.item(index, column)
            if item is None:
                continue
            handled = row["handling"] in ("resolved", "ignored")
            item.setForeground(QBrush(QColor("#94a3b8")) if handled else (
                QBrush(QColor("#dc2626")) if column == 3 and row["status"] == "异常" else QBrush()
            ))
            item.setBackground(QBrush(QColor(
                "#f1f5f9" if row["handling"] == "resolved" else "#fffbeb"
            )) if handled else QBrush())
        label = self._handling_label(row["handling"])
        handling_item = self.table.item(index, 7)
        if handling_item is not None:
            handling_item.setText(label)
            handling_item.setToolTip(label)
        controls = self.table.cellWidget(index, 7)
        if controls:
            # Keep a newer click visible while its save is queued.
            displayed = self.handling_updates.displayed_value(row["job_uuid"], row["handling"])
            for name, value in (("ResolveAction", "resolved"), ("IgnoreAction", "ignored")):
                button = controls.findChild(QPushButton, name)
                if button is not None:
                    button.setChecked(displayed == value)
        return

    def cell_double_clicked(self, row_index: int, column: int):
        if column != 1:
            return
        item = self.table.item(row_index, column)
        if not item:
            return
        QApplication.clipboard().setText(item.text())
        QToolTip.showText(QCursor.pos(), "已写入剪贴板", self.table, self.table.visualItemRect(item), 1800)
        self.subtitle.setText(f"已复制任务名：{item.text()}")

    def table_context_menu(self, point: QPoint):
        if self.table.indexAt(point).row() < 0:
            return
        self.table.selectRow(self.table.indexAt(point).row())
        row = self.selected_row()
        if not row or not row["wrapped"]:
            return
        menu = QMenu(self)
        analyze = menu.addAction("执行 AI 分析")
        retry = menu.addAction("手动重试")
        menu.addSeparator()
        recycle = menu.addAction("放入回收站")
        analyze.setToolTip("将本条异常证据交给已保存的 AI 后端分析。循环任务不调用 AI。")
        retry.setToolTip("确认风险后向影刀提交本条任务的立即重试。")
        recycle.setToolTip("确认后从异常列表移入回收站并停止补查，可在回收站恢复。")
        chosen = menu.exec(self.table.viewport().mapToGlobal(point))
        if chosen == analyze:
            self.analyze_selected()
        elif chosen == retry:
            self.retry_selected()
        elif chosen == recycle:
            self.recycle_selected()

    def recycle_selected(self):
        row = self.selected_row()
        if not row:
            return
        if QMessageBox.question(self, "放入回收站", f"将“{row['task_name']}”放入回收站？") != QMessageBox.Yes:
            return

        def recycled(_):
            self._drop_tray_alert(row["job_uuid"])
            self.refresh_records()

        self.run_cli(["recycle", "--job", row["job_uuid"]], recycled, "放入回收站")

    def open_recycle(self):
        self.run_cli(["data", "--view", "recycle"], self.show_recycle_dialog, "读取回收站")

    def show_recycle_dialog(self, rows):
        dialog = RecycleDialog(rows, self)

        def restore(job_uuid: str):
            self.run_cli(["restore", "--job", job_uuid], lambda _: self.recycle_restored(dialog), "恢复记录")

        dialog.restore_requested.connect(restore)
        dialog.exec()

    def recycle_restored(self, dialog: QDialog):
        dialog.accept()
        self.refresh_records()

    def open_screenshot(self):
        if self.current_screenshot:
            ZoomImageDialog(self.current_screenshot, self).exec()

    def save_settings(self):
        for field, label in ((self.start_time.text(), "开始时间"), (self.end_time.text(), "结束时间")):
            try:
                datetime.strptime(field, "%H:%M")
            except ValueError:
                QMessageBox.warning(self, "设置错误", f"{label}必须使用 HH:mm 格式。")
                return
        updated = dict(self.settings)
        updated.update(
            {
                "start_time": self.start_time.text(),
                "end_time": self.end_time.text(),
                "codex_model": self.codex_model.currentText().strip(),
                "ai_backend": self.ai_backend.currentData(),
                "ai_api_base_url": self.ai_api_base.text().strip(),
                "ai_api_model": self.ai_api_model.text().strip(),
                "frequency_minutes": self.frequency.value(),
                "recovery_batch_size": self.recovery_batch.value(),
                "loop_error_threshold": self.loop_threshold.value(),
                "loop_task_names": self.loop_task_names.toPlainText().splitlines(),
                "read_roster": self.roster.isChecked(),
                "ai_auto_retry": self.auto_retry.isChecked(),
                "max_auto_retries": self.max_retries.value(),
                "retry_timeout_minutes": self.retry_timeout.value(),
                "block_if_same_task_running": self.guard_running.isChecked(),
                "block_high_risk_keywords": self.guard_risk.isChecked(),
                "block_if_evidence_insufficient": self.guard_evidence.isChecked(),
                "require_recent_success": self.guard_success.isChecked(),
                "retry_blacklist": [x.strip() for x in self.blacklist.toPlainText().splitlines() if x.strip()],
                "retry_block_keywords": [x.strip() for x in self.risk_words.toPlainText().splitlines() if x.strip()],
            }
        )
        def complete(settings):
            self.settings = settings
            if self.loop_task_names.toPlainText().splitlines() == updated["loop_task_names"]:
                self.loop_task_names.setPlainText("\n".join(settings.get("loop_task_names", [])))
            if self.ai_api_key.text() == entered_key:
                self.ai_api_key.clear()
            self.codex_session_hint.setText("专用 exec 会话 · 当前模型：" + settings.get("codex_model", self.codex_model.currentText()))
            self.reset_next_due()
            self.update_side_status()
            QMessageBox.information(self, "设置", "设置已保存，新计划立即生效。")

        entered_key = self.ai_api_key.text().strip()
        if updated["ai_backend"] == "api":
            updated.pop("codex_model", None)
            private = json.dumps({"settings": updated, "key": entered_key}, ensure_ascii=False)
            self.run_cli(["settings-save-private"], complete, "保存设置", stdin_payload=private)
        else:
            # Hidden API inputs may contain unsaved edits. Only use the saved profile.
            for field in ("ai_api_base_url", "ai_api_model"):
                updated[field] = self.settings.get(field, "")
            self.run_cli(["settings-save", json.dumps(updated, ensure_ascii=False, separators=(",", ":"))], complete, "保存设置")

    def test_ai_connection(self):
        self.ai_test_button.setEnabled(False)
        payload = json.dumps({"base": self.ai_api_base.text(), "model": self.ai_api_model.text(),
                              "key": self.ai_api_key.text().strip()}, ensure_ascii=False)

        def complete(_):
            self.ai_test_button.setEnabled(True)
            QMessageBox.information(self, "连接测试", "API 模型已返回文本。")

        def failed(message):
            self.ai_test_button.setEnabled(True)
            QMessageBox.warning(self, "连接测试失败", message)

        self.run_cli(["ai-api-test"], complete, "测试连接", failed, stdin_payload=payload)

    def initialize_codex_session(self):
        answer = QMessageBox.question(
            self,
            "初始化 Codex 分析会话",
            "将创建一个新的本地 Codex 只读分析会话，并替换当前 CODEX_SESSION_ID。\n"
            "模型和其他配置不会改变。是否继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.codex_session_button.setEnabled(False)
        self.codex_session_hint.setText("正在连接本机 Codex 并验证结构化输出…")

        def complete(result):
            self.codex_session_button.setEnabled(True)
            self.codex_session_hint.setText(f"专用分析会话已就绪 · {result.get('model', '')}")
            QMessageBox.information(self, "Codex 会话", "专用分析会话初始化成功。")

        def failed(message):
            self.codex_session_button.setEnabled(True)
            self.codex_session_hint.setText("初始化失败，请检查 Codex 登录和网络状态")
            QMessageBox.warning(self, "Codex 会话初始化失败", message)

        self.run_cli(["ai-session-init"], complete, "初始化 Codex 会话", failed)

    def set_column_visible(self, column: int, visible: bool):
        self.table.setColumnHidden(column, not visible)
        if not self.settings:
            return
        self.settings["hidden_columns"] = [
            self.headers[index] for index, action in enumerate(self.column_actions) if not action.isChecked()
        ]

    def toggle_pause(self):
        if not self.settings:
            return
        updated = dict(self.settings)
        updated["paused"] = not bool(updated.get("paused"))
        payload = json.dumps(updated, ensure_ascii=False, separators=(",", ":"))

        def complete(settings):
            self.settings = settings
            self.update_side_status()
            self.reset_next_due()

        self.run_cli(["settings-save", payload], complete, "更新巡检状态")

    def on_schedule_tick(self):
        if self.exit_requested or self.sync_in_progress:
            return
        self.update_schedule_labels()
        if not should_start_scheduled_scan(datetime.now(), self.settings, self.next_due, self.scan_in_progress):
            return
        self.scan_in_progress = True
        self.sync_button.setEnabled(False)
        self.scan_button.setEnabled(False)
        self.update_schedule_labels()

        def complete(result):
            self.scan_in_progress = False
            self.sync_button.setEnabled(True)
            self.scan_button.setEnabled(True)
            if not result.get("skipped"):
                self.last_scan_at = parse_local_time(result.get("updatedAt", "")) or datetime.now()
            self.show_scan_alerts(result)
            self.refresh_records()
            self.reset_next_due()

        self.run_cli(["scan"], complete, "后台巡检", lambda message: self.background_scan_error(message))

    def background_scan_error(self, message: str):
        self.sync_button.setEnabled(True)
        self.scan_in_progress = False
        self.scan_button.setEnabled(True)
        self.subtitle.setText("巡检失败：" + message)
        self.reset_next_due()

    def restore_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def restart_application(self):
        if self.exit_requested or self.restart_requested: return
        try:
            start_restart_waiter()
        except Exception as error:
            reference = record_diagnostic("gui:restart", error)
            QMessageBox.warning(self, "重启失败", "无法启动重启程序，当前哨兵保持运行。" + ("\n诊断编号：" + reference if reference else ""))
            return
        self.restart_requested = True
        self.exit_application()

    def exit_application(self):
        if self.exit_requested:
            return
        self.exit_requested = True
        self.tray_timer.stop()
        self.tray_queue.clear()
        self.timeout_page.shutdown()
        self.details_timer.stop()
        self.update_handling_history_actions()
        self.exit_deadline = time.monotonic() + 5
        self.scheduler.stop()
        self.refresh_requested = False
        self.refresh_requested_job_uuid = ""
        self.pause_button.setEnabled(False)
        self.exit_button.setEnabled(False)
        self.restart_button.setEnabled(False)
        self.side_status.setText("● 正在重启程序…" if self.restart_requested else "● 正在退出巡检…")
        for _, worker, _ in tuple(self.workers):
            local_writes = {"handle", "handle-before", "ignore-loops", "resolve", "settings-save", "settings-save-private", "recycle", "restore"}
            worker.request_stop(max(0, self.exit_deadline - time.monotonic())
                                if worker.arguments[0] in local_writes else 0)
        self.exit_timer.start()
        self._finish_exit_when_idle()

    def _finish_exit_when_idle(self):
        if not self.exit_requested:
            return
        if self.workers or self.handling_updates.has_work() or self.timeout_page.writing:
            if time.monotonic() < self.exit_deadline:
                return
            # A stuck callback/queue must never leave an invisible locked instance.
            self.exit_timer.stop()
            if self.force_exit_callback:
                self.force_exit_callback()
            return
        self.exit_timer.stop()
        self.tray.hide()
        self.hide()
        QApplication.quit()

    def closeEvent(self, event):
        if self.exit_requested:
            event.accept()
            return
        event.ignore()
        self.hide()
        if self.tray_timer.isActive():
            return
        self.tray_target = ""
        self.tray.showMessage("RPA Sentinel · 异常哨兵", "控制台已缩到后台，巡检仍会继续运行。", QSystemTrayIcon.Information, 2500)

    def showEvent(self, event):
        super().showEvent(event)
        if self.start_hidden:
            self.start_hidden = False
            QTimer.singleShot(0, self.hide)


def install_gui_exception_handler(window):
    previous = sys.excepthook
    showing = False

    def report(error_type, error, tb):
        nonlocal showing
        reference = record_diagnostic("gui:callback", error.with_traceback(tb))
        if window.exit_requested or showing:
            return
        showing = True
        try:
            message = "界面操作出现异常，请刷新核对处理状态。"
            if reference:
                message += "\n诊断编号：" + reference
            if hasattr(window, "subtitle"):
                window.subtitle.setText(message.replace("\n", " · "))
            QMessageBox.warning(window if isinstance(window, QWidget) else None, "界面操作异常", message)
        finally:
            showing = False

    sys.excepthook = report
    return previous


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("RPA Sentinel")
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(APP_STYLE)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    instance_lock = QLockFile(str(DATA_DIR / "qt_console.lock"))
    instance_lock.setStaleLockTime(0)
    if not instance_lock.tryLock(100):
        if "--web" in sys.argv:
            from app.web_console import activate_existing
            if activate_existing():
                return 0
        QMessageBox.information(None, "RPA Sentinel", "巡检控制台已在后台运行，请从系统托盘打开。")
        return 0
    application_tree = None
    previous_exception_handler = sys.excepthook

    def finish_process(exit_code=0):
        # Release the instance lock before ending the complete owned process tree.
        instance_lock.unlock()
        if application_tree:
            try:
                application_tree.terminate(exit_code)
            finally:
                os._exit(exit_code)

    exit_code = 1
    try:
        if os.name == "nt":
            # Own the GUI and ALL descendants, including initialization PowerShell.
            application_tree = WindowsProcessTree()
        if not (ROOT / ".env").exists():
            initializer = ROOT / "app" / "初始化配置.ps1"
            if initializer.exists():
                subprocess.run(
                    ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(initializer), "-ProjectDir", str(ROOT)],
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
        if "--web" in sys.argv:
            from app.web_console import WebConsole
            if not (ROOT / "web" / "dist" / "live" / "index.html").is_file():
                QMessageBox.warning(None, "异常哨兵", "缺少正式页面。请在 web 目录执行 npm ci 和 npm run build。")
                return 1
            window = WebConsole()
        else:
            window = MainWindow(start_hidden="--start-hidden" in sys.argv)
        install_gui_exception_handler(window)
        window.force_exit_callback = finish_process
        window.show()
        exit_code = app.exec()
    finally:
        sys.excepthook = previous_exception_handler
        instance_lock.unlock()
        if application_tree:
            finish_process(exit_code)
    return exit_code


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--restart-after":
        raise SystemExit(restart_after_process(int(sys.argv[2])))
    if "--desktop" not in sys.argv and "--web" not in sys.argv:
        sys.argv.append("--web")
    # Reuse this module when the tray lazily imports the desktop tools.
    sys.modules.setdefault("app.qt_console", sys.modules[__name__])
    raise SystemExit(main())
