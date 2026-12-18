"""Process-local command boundary. Only explicitly listed operations reach the host."""
from __future__ import annotations

import ctypes
import json
import os
import threading
import time
from datetime import datetime

from . import config, monitor, storage, timeout_cache
from .loop_handling import ignore_loop_anomalies
from .scheduling import calculate_next_due
from .web_records import _display
from .web_settings import load_saved_settings

READS = {"overview", "records", "screenshot", "mark"}
OPTIONS = {"settings", "save-settings", "test-ai", "stats", "stats-rules", "clear-stats"}
ACTIONS = {"action", "schedule", "schedules", "cancel-schedule", "analyze"}
ROUTES = READS | OPTIONS | ACTIONS | {
    "status", "pause", "scan", "sync", "plans", "desktop", "preview-loops", "ignore-loops", "restart"
}


def _clean(value):
    return _display(value, 220)


def _minutes(value):
    return value if type(value) is int and value > 0 else None


def plans():
    """Return a projection of the last verified account's draft, never a write payload."""
    rows = []
    for plan in timeout_cache.read_review().values():
        for field in plan["fields"]:
            suggestion = field.get("suggestion") or {}
            value = field.get("current")
            rows.append({
                "name": _clean(plan["name"]), "enabled": plan["enabled"] is True,
                "field": _clean(field["name"]),
                "current": None if not value else _minutes(value["minutes"]) if value["enabled"] else 0,
                "formula": _minutes(suggestion.get("value")), "ai": _minutes(field.get("ai_value")),
                "samples": len(suggestion.get("samples", [])),
                "note": _clean(field.get("ai_note") or field.get("note") or suggestion.get("reason")),
                "draft": _clean(field.get("text")), "source": _clean(field.get("source")),
            })
    return {"rows": rows}


def _rss():
    if os.name != "nt":
        return None
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD),
                    ("peak", ctypes.c_size_t), ("working", ctypes.c_size_t),
                    ("other", ctypes.c_size_t * 6)]
    data = Counters()
    data.cb = ctypes.sizeof(data)
    if ctypes.windll.psapi.GetProcessMemoryInfo(wintypes.HANDLE(-1), ctypes.byref(data), data.cb):
        return round(data.working / 1048576, 1)
    return None


class Service:
    def __init__(self, records, settings, actions, deliver, open_tool, restart):
        self.records, self.settings, self.actions = records, settings, actions
        self.deliver, self.open_tool, self.restart = deliver, open_tool, restart
        self.lock = threading.RLock()
        self.started = time.monotonic()
        self.cpu_sample = (self.started, time.process_time())
        self.cpu = None
        self.job = ""
        self.serial = 0
        self.message = ""
        self.problem = ""
        self.action_problem = ""
        self.closing = threading.Event()
        self.wake = threading.Event()
        self.events = []
        self.dispatched = threading.Lock()
        self.reload()

    def reload(self):
        with self.lock:
            self.stamp = self._stamp()
            try:
                prefs = load_saved_settings()
                due = calculate_next_due(datetime.now(), prefs)
                if not prefs.get("paused") and not due:
                    raise ValueError("无效时段")
                self.config_problem = ""
            except (OSError, ValueError, TypeError):
                prefs = {**config.DEFAULT_SETTINGS, "paused": True}
                due = None
                self.config_problem = "巡检设置无法读取，已暂停。请核对 data/settings.json 后重新加载。"
            self.prefs, self.due = prefs, due
            self.wake.set()

    @staticmethod
    def _stamp():
        try:
            return config.SETTINGS_FILE.stat().st_mtime_ns
        except FileNotFoundError:
            return 0

    def status(self):
        with self.lock:
            if self._stamp() != self.stamp:
                self.reload()
            last = storage.read_json("monitor_state.json", {}, initialize=False)
            elapsed, used = self.cpu_sample
            now, cpu_time = time.monotonic(), time.process_time()
            if now - elapsed >= 1:
                self.cpu = round(100 * max(0, cpu_time - used) / (now - elapsed) / (os.cpu_count() or 1), 2)
                self.cpu_sample = (now, cpu_time)
            return {
                "next": self.due.strftime("%Y-%m-%d %H:%M") if self.due else "",
                "last": str(last.get("lastScanAt", ""))[:25],
                "events": self.events[:16], "serial": self.serial, "job": self.job, "message": self.message,
                "problem": self.config_problem or self.problem, "actionProblem": self.action_problem,
                "paused": bool(self.prefs.get("paused")), "roster": bool(self.prefs["read_roster"]),
                "frequency": self.prefs["frequency_minutes"], "start": self.prefs["start_time"],
                "end": self.prefs["end_time"], "landing": self.prefs.get("web_start_page", "运行看板"),
                "backend": self.prefs["ai_backend"], "automatic": bool(self.prefs.get("ai_auto_retry")),
                "configured": all(config.env(k) for k in ("YINGDAO_ACCESS_KEY_ID", "YINGDAO_ACCESS_KEY_SECRET")),
                "memory": _rss(), "cpu": self.cpu, "seconds": int(now - self.started),
            }

    def start(self, mode):
        with self.lock:
            if self._stamp() != self.stamp:
                self.reload()
            if self.config_problem:
                raise ValueError(self.config_problem)
            if self.closing.is_set() or self.job:
                raise ValueError("正在执行其他巡检或同步，请稍后核对。")
            self.job = mode
            self.problem = self.message = ""
            threading.Thread(target=self._work, args=(mode,), daemon=True, name="patrol").start()
        return {"started": True}

    def _work(self, mode):
        failed, message = "", ""
        try:
            if mode == "sync":
                result = monitor.sync_pending()
                message = f"同步完成，已解决 {result.get('recoverySync', {}).get('resolved', 0)} 条"
                if result.get("terminalSync", {}).get("ok") is False:
                    failed = "异常已同步，部分终态未完成复核"
            else:
                result = monitor.run_scan(force=mode == "scan")
                message = f"巡检完成，读取 {result.get('fetched', 0)} 条执行记录"
            if result.get("skipped"):
                message = "已跳过本轮"
                if not result.get("ok"):
                    failed = "排班读取失败，检查飞书登录和日历配置"
                elif result["skipped"] == "execution_sync_busy":
                    failed = "已有同步操作，本轮未执行"
                else:
                    message = _clean(result.get("message")) or message
            elif result.get("ok") is False:
                failed, message = "本轮未完成，请核对巡检日志", ""
            if result.get("notifications"):
                try:
                    events = self.deliver(result["notifications"]) or []
                    if events:
                        self.events = (events + self.events)[:16]
                except Exception as error:
                    storage.record_diagnostic("web:alerts", error)
                    failed = failed or "巡检完成，通知发送失败"
        except Exception as error:
            reference = storage.record_diagnostic("web:patrol", error)
            failed = "本轮未完成，请检查连接与权限" + (" · " + reference if reference else "")
        finally:
            with self.lock:
                self.job = ""
                self.message, self.problem = message, failed
                self.serial += 1
                self.reload()

    def patrol(self):
        while not self.closing.is_set():
            try:
                with self.lock:
                    if self.closing.is_set():
                        return
                    self.wake.clear()
                    if self._stamp() != self.stamp:
                        self.reload()
                    if not self.job and self.due and datetime.now() >= self.due:
                        self.start("scheduled")
            except Exception as exc:
                self.problem = "巡检调度失败 · " + storage.record_diagnostic("web:timer", exc)
            self.wake.wait(2)

    def dispatch(self):
        while not self.closing.is_set():
            try:
                with self.dispatched:
                    if self.closing.is_set():
                        return
                    if self.actions.tick():
                        with self.lock:
                            self.serial += 1
                self.action_problem = ""
            except Exception as exc:
                if not self.action_problem:
                    self.action_problem = "定时队列待核对 · " + storage.record_diagnostic("web:queue", exc)
            self.closing.wait(15)

    def handle(self, route, body):
        if self.closing.is_set() or route not in ROUTES:
            raise ValueError("操作不可用")
        if route in READS:
            return self.records.handle(route, body)
        if route in OPTIONS:
            result = self.settings.handle(route, body)
            if route == "save-settings":
                self.reload()
            return result
        if route in ACTIONS:
            return self.actions.handle(route, body)
        if route == "status":
            return self.status()
        if route == "pause":
            if type(body.get("paused")) is not bool:
                raise ValueError("暂停状态无效")
            with storage.anomaly_transaction():
                raw = json.loads(config.SETTINGS_FILE.read_text(encoding="utf-8-sig")) if config.SETTINGS_FILE.exists() else {}
                raw["paused"] = body["paused"]
                storage.write_json("settings.json", raw)
            self.reload()
            return self.status()
        if route in ("scan", "sync"):
            return self.start(route)
        if route == "plans":
            return plans()
        if route == "preview-loops":
            return ignore_loop_anomalies()
        if route == "ignore-loops":
            if not body.get("revision"):
                raise ValueError("请先预览本次批量操作")
            return ignore_loop_anomalies(body["revision"])
        if route == "desktop" and body.get("key") in ("plans", "settings", "stats", "monitor"):
            self.open_tool(body["key"])
            return {"opened": True}
        if route == "restart" and body.get("confirm") is True:
            if self.job:
                raise ValueError("请等待巡检或同步结束")
            self.restart()
            return {"restarting": True}
        raise ValueError("操作不可用")
