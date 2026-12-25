"""Process-local command boundary. Only explicitly listed operations reach the host."""
from __future__ import annotations

import ctypes
import json
import os
import threading
import time
from datetime import datetime

from . import config, monitor, resources, storage, web_views, web_plans, statistics
from .loop_handling import ignore_loop_anomalies
from .scheduling import calculate_next_due
from .web_connection import ConnectionStatus
from .web_records import SelectionChanged, _display
from .web_settings import load_saved_settings

READS = {"overview", "records", "timeline", "screenshot", "mark", "batch-mark"}
OPTIONS = {"settings", "save-settings", "test-ai", "stats", "stats-rules", "clear-stats", "plugin-version", "init-ai"}
ACTIONS = {"action", "schedule", "schedules", "cancel-schedule", "analyze"}
ROUTES = READS | OPTIONS | ACTIONS | web_plans.ROUTES | web_views.ROUTES | {
    "status", "resource-history", "pause", "scan", "sync", "bootstrap", "stats-detail", "preview-loops", "ignore-loops", "restart"
}


def _clean(value):
    return _display(value, 220)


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
    def __init__(self, records, settings, actions, deliver, restart):
        self.records, self.settings, self.actions = records, settings, actions
        self.deliver, self.restart = deliver, restart
        self.views = web_views.LocalViews()
        self.plans = web_plans.WebPlans()
        self.link = ConnectionStatus()
        self.settings.detect_plugin = self.link.detect
        self.actions.link = self.link
        self.last_source, self.source_at = self.views.last_read()
        self.lock = threading.RLock()
        self.started = time.monotonic()
        self.cpu_sample = (self.started, time.process_time())
        self.cpu = None
        self.resources = resources.Sampler()
        self.job = ""
        self.serial = self.scan_serial = 0
        self.message = ""
        self.problem = ""
        self.action_problem = ""
        self.closing = threading.Event()
        self.wake = threading.Event()
        self.events = self.views.events()
        self.dispatched = threading.Lock()
        self.reload()

    def busy(self):
        return bool(self.job or self.plans.busy or self.plans.writing)

    def shutdown(self):
        self.link.shutdown()
        self.plans.shutdown()
        statistics.forget_samples()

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

    def status(self, *, check_plugin=False):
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
                "events": self.events[:100], "serial": self.serial, "scanSerial": self.scan_serial, "job": self.job, "message": self.message,
                **self.link.snapshot(check_plugin), "lastSourceAt": int(self.source_at * 1000),
                "connection": self.prefs.get("yingdao_connection", "fallback"), "lastSource": self.last_source,
                "epoch": self.views.epoch, "problem": self.config_problem or self.problem or self.views.problem, "actionProblem": self.action_problem,
                "paused": bool(self.prefs.get("paused")), "roster": bool(self.prefs["read_roster"]),
                "frequency": self.prefs["frequency_minutes"], "start": self.prefs["start_time"],
                "end": self.prefs["end_time"], "landing": self.prefs.get("web_start_page", "运行看板"),
                "backend": self.prefs["ai_backend"], "automatic": bool(self.prefs.get("ai_auto_retry")),
                "configured": all(config.env(k) for k in ("YINGDAO_ACCESS_KEY_ID", "YINGDAO_ACCESS_KEY_SECRET")),
                "sampleAt": self.resources.stamp, "resourceProblem": self.resources.problem,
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
                console = self.plans.manual_console()
                result = monitor.sync_pending(console=console, link=self.link)
                message = f"同步完成，已解决 {result.get('recoverySync', {}).get('resolved', 0)} 条"
                if result.get("terminalSync", {}).get("ok") is False:
                    failed = "异常已同步，部分终态未完成复核"
            else:
                result = monitor.run_scan(force=mode == "scan", link=self.link)
                message = f"巡检完成，读取 {result.get('fetched', 0)} 条执行记录"
            source = result.get("connectionSource")
            if result.get("ok") and not result.get("skipped") and source in ("key", "fallback", "plugin"):
                with self.lock:
                    self.last_source, self.source_at = self.views.last_read(source)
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
                        self.events = self.views.events(events)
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
                self.scan_serial += 1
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
            # A platform counter can fail before a sample reaches SQLite.
            # Monitoring the service must never terminate the patrol scheduler.
            try:
                self.resources.tick(self.views.scope, _rss)
            except Exception:
                self.resources.problem = "资源计数器读取失败，巡检继续运行。"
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
        if route in ("action", "schedule", "analyze", "batch-mark") and "batchEpoch" in body:
            if type(body["batchEpoch"]) is not int or body["batchEpoch"] != self.views.epoch:
                return {"state": "blocked", "message": "连接或本机缓存已变更，请重新选择记录。"}
        if route == "resource-history":
            return resources.history(self.views.scope, body.get("hours"))
        if route == "bootstrap":
            return self.views.bootstrap()
        if route in web_views.ROUTES:
            return self.views.handle(route, body)
        if route in web_plans.ROUTES:
            return self.plans.handle(route, body)
        if route == "stats-detail":
            return statistics.details(body)
        if route in READS or route in OPTIONS:
            epoch = self.views.epoch
            if route == "save-settings":
                with self.plans.lock:
                    if self.busy():
                        raise ValueError("正在巡检或处理计划，请完成后再保存设置")
                    # A pending review belongs to the account that produced it.
                    if self.plans.save_due and not self.plans.persist_review():
                        raise ValueError("计划草稿保存失败，请检查数据目录后再切换设置。")
                    result = self.settings.handle(route, body)
                    if isinstance(result, dict) and result.get("values", {}).get("yingdao_connection") == "key":
                        self.plans.clear_session()
                    self.views.refresh_scope()
                    if self.views.epoch != epoch:
                        self.plans.shutdown()
                        self.plans = web_plans.WebPlans()
                        self.events = self.views.events()
                        self.last_source, self.source_at = self.views.last_read()
                        statistics.forget_samples()
                self.reload()
            else:
                delegate = self.records if route in READS else self.settings
                try:
                    result = delegate.handle(route, body)
                except SelectionChanged:
                    if route != "batch-mark":
                        raise
                    return {"state": "blocked", "message": "勾选的记录已变化，本批未写入。请重新核对。"}
                self.views.remember(route, body, result, epoch)
            return result
        if route in ACTIONS:
            return self.actions.handle(route, body)
        if route == "status":
            result = self.status(check_plugin=body.get("checkPlugin") is True)
            if body.get("includeViews") is True:
                result["local"] = self.views.bootstrap()
            return result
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
        if route == "preview-loops":
            return ignore_loop_anomalies()
        if route == "ignore-loops":
            if not body.get("revision"):
                raise ValueError("请先预览本次批量操作")
            return ignore_loop_anomalies(body["revision"])
        if route == "restart" and body.get("confirm") is True:
            if self.busy():
                raise ValueError("请等待巡检、同步或计划处理结束")
            self.restart()
            return {"restarting": True}
        raise ValueError("操作不可用")
