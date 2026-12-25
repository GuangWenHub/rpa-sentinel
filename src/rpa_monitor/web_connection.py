"""Route patrol history only. Production writes never travel through the signed reader."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import re
from threading import Event, Lock, Thread
from time import monotonic, sleep

from .plan_browser_bridge import BrowserReadSession, BrowserUnavailable, ReadBridge
from .plan_timeout import APPLICATION_HISTORY, TASK_HISTORY, ConsoleRateLimited, ConsoleReadError, LoginExpired
from .rules import normalize_job
from .yingdao import status_cn

PATROL_PORT = 38440
VERSION = "sentinel.version"
_TZ = timezone(timedelta(hours=8))
_FORMAT = "%Y-%m-%d %H:%M:%S"
_MISSING = "未连接配套插件，请核对配对文件，重新加载随附插件并开启自动连接。"
_OFF = "请在已配对的插件中开启「允许读取巡检历史」。"


def connection_mode(settings):
    # config.load_settings supplies the default for all pre-switch installations.
    mode = settings.get("yingdao_connection", "key")
    if mode not in ("plugin", "fallback", "key"):
        raise ValueError("请选择有效的影刀连接方式")
    return mode


class PatrolBridge(ReadBridge):
    """The plan port never authorizes dashboard reads; this channel has its own opt-in."""

    channel = "patrol"
    allowed_paths = frozenset((VERSION, TASK_HISTORY, APPLICATION_HISTORY))

    def __init__(self):
        super().__init__(PATROL_PORT)

    def version(self, stop):
        data = self.exchange(VERSION, None, None, stop, timeout=11)
        value = data.get("version")
        if (data.get("code") != "200" or not isinstance(value, str)
                or not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){1,3}", value)
                or type(data.get("patrol")) is not bool):
            raise BrowserUnavailable()
        return {"version": value, "patrol": data["patrol"]}


class PluginOffline(ValueError):
    """The paired extension did not reply to the version challenge."""


def plugin_version(stop=None):
    """Version handshake needs no console login, account data or business sample."""
    try:
        bridge = PatrolBridge()
        try:
            return bridge.version(stop or Event())
        finally:
            bridge.close()
    except BrowserUnavailable:
        raise PluginOffline(_MISSING) from None
    except OSError:
        raise ValueError("配对或本机连接通道不可用，请检查插件配对和巡检状态。") from None


class ConnectionStatus:
    """Only visible dashboards request checks. Active patrol owns the shared port."""

    def __init__(self):
        self._lock = Lock()
        self._worker = None
        self._cancel = Event()
        self._reserved = self._closed = False
        self._checked = None
        self._details = {"state": "unknown"}
        self._active = ""

    def _observe(self, state, info=None):
        self._checked = monotonic()
        self._details = {"state": state, "checkedAt": datetime.now().astimezone().isoformat(timespec="seconds")}
        if info:
            self._details.update(version=info["version"], patrol=info["patrol"])

    def _probe(self, stop):
        try:
            info = plugin_version(stop)
            state = "online"
        except PluginOffline:
            info, state = None, "offline"
        except Exception:
            info, state = None, "unavailable"
        with self._lock:
            if not stop.is_set():
                self._observe(state, info)

    def _start(self, force=False):
        # Called under _lock. Multiple tabs and the settings button share one request.
        if self._closed or self._reserved:
            return None
        if self._worker and self._worker.is_alive():
            return self._worker
        if not force and self._checked is not None and monotonic() - self._checked < 45:
            return None
        self._cancel = Event()
        self._worker = Thread(target=self._probe, args=(self._cancel,), daemon=True, name="plugin-status")
        self._worker.start()
        return self._worker

    def detect(self):
        with self._lock:
            worker = self._start(force=True)
            stop = self._cancel
        if worker:
            worker.join(13)
        with self._lock:
            if not worker or worker.is_alive() or stop.is_set():
                raise ValueError("巡检通道正忙或检测超时，请稍后重试。")
            if self._details["state"] != "online":
                raise ValueError(_MISSING if self._details["state"] == "offline" else "无法检查插件，请核对本机配对和连接通道。")
            return {key: self._details[key] for key in ("version", "patrol")}

    def snapshot(self, check=False):
        with self._lock:
            if check:
                self._start()
            fresh = self._checked is not None and monotonic() - self._checked < 65
            checking = bool(self._worker and self._worker.is_alive() and not self._cancel.is_set())
            return {"activeSource": self._active, "plugin": {
                **(self._details if fresh else {"state": "unknown"}), "checking": checking}}

    def reserve(self):
        with self._lock:
            self._reserved = True
            self._cancel.set()
            worker = self._worker
        if worker:
            worker.join()  # The version exchange checks cancellation every 250 ms.

    def report(self, source, state=None, info=None):
        with self._lock:
            self._active = source
            if state:
                self._observe(state, info)

    def release(self, source=""):
        with self._lock:
            self._reserved = False
            self._active = source

    def shutdown(self):
        with self._lock:
            self._closed = True
            self._cancel.set()
            worker = self._worker
        if worker:
            worker.join(2)


def _stamp(raw):
    if isinstance(raw, str):
        try:
            instant = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return (instant.astimezone(_TZ).replace(tzinfo=None) if instant.tzinfo else instant)
        except (ValueError, OverflowError):
            pass
    return None


def _job(row, tasks):
    uid = row["jobUuid"]
    task = tasks.get(row.get("sceneInstUuid"), {})
    status = row.get("jobStatus") or row.get("status")
    when = (row.get("triggerTime") or task.get("createTime") or row.get("createTime"))
    if (not isinstance(status, str) or not status.strip() or not _stamp(when)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", uid)):
        raise ValueError("控制台执行记录缺少时间、状态或合法执行 ID")
    job = {"jobUuid": uid, "triggerTime": when, "status": status, "statusCn": status_cn(status)}
    for field in ("sceneInstUuid", "robotUuid", "robotName", "robotClientName", "robotClientUuid",
                  "startTime", "endTime", "remark", "scheduleUuid", "taskName"):
        value = row.get(field)
        if isinstance(value, str) and value.strip():
            job[field] = value
    if task.get("sourceType") != "api":
        name = task.get("taskName") or row.get("sceneName")
        if isinstance(name, str) and name:
            job.setdefault("taskName", name)
    if task.get("scheduleUuid"):
        job.setdefault("scheduleUuid", task["scheduleUuid"])
    if not job.get("taskName") and not job.get("robotName"):
        raise ValueError("控制台未提供任务或应用名称")
    return normalize_job(job)


class PatrolClient:
    """One bounded scan. A transport failover sticks to OAPI for the rest of this scan."""

    def __init__(self, mode, api_factory, link=None):
        self.link = link
        self.last_read = ""
        self._plugin_info = None
        self.mode, self.api_factory = mode, api_factory
        self.source = "key" if mode == "key" else "plugin"
        self._api = self._bridge = self._session = None
        self._stopped = Event()
        self._index, self._dates, self._days = {}, {}, set()
        self._failed = ""
        self._last_request = 0.0
        self._requests = self.last_list_pages = 0

    def close(self):
        self._stopped.set()
        if self._bridge is not None:
            self._bridge.close()
            self._bridge = self._session = None
        # AI work and a fallback API read no longer need the extension port.
        if self.link:
            self.link.release(self.last_read)

    def _report(self, source, state=None, info=None):
        if self.link:
            self.link.report(source, state, info)

    def _read(self, read, api):
        if self._failed:
            raise RuntimeError(self._failed)
        if self.source == "plugin":
            try:
                if not self._session:
                    self._report("connecting")
                    self._bridge = PatrolBridge()
                    self._plugin_info = self._bridge.version(self._stopped)
                    self._report("", "online", self._plugin_info)
                    if not self._plugin_info["patrol"]:
                        raise BrowserUnavailable("paused")
                    self._session = BrowserReadSession(self._bridge, self._stopped)
                self._report("plugin")
                before = self._requests
                result = read()
                self.last_read = "plugin"
                if self._requests != before:  # Cached job lookups do not prove a live connection.
                    self._report("plugin", "online", self._plugin_info)
                return result
            except (BrowserUnavailable, LoginExpired, ConsoleReadError, ConsoleRateLimited, OSError) as exc:
                if isinstance(exc, OSError):
                    self._report("", "unavailable")
                elif isinstance(exc, BrowserUnavailable) and str(exc) not in ("paused", "manual", "missing"):
                    self._report("", "offline")
                elif str(exc) == "paused" and self._plugin_info:
                    self._report("", "online", {**self._plugin_info, "patrol": False})
                self.close()
                if self.mode != "fallback":
                    self._failed = _OFF if str(exc) == "paused" else (
                        "请在影刀页面重新检查登录和授权。" if isinstance(exc, LoginExpired)
                        or str(exc) == "manual" else _MISSING)
                    raise RuntimeError(self._failed) from None
                self.source = "fallback"
        self._report(self.source)
        if self._api is None:
            self._api = self.api_factory()
        result = api(self._api)
        self.last_read = self.source
        return result

    def remember(self, jobs):
        if self.source == "plugin":
            self._dates.update({row["jobUuid"]: row.get("triggerTime") or row.get("startTime")
                                for row in jobs if row.get("jobUuid")})

    def _budget(self):
        if self._requests >= 300:
            raise RuntimeError("本轮控制台历史读取已达到分页上限")
        sleep(max(0, 0.18 - (monotonic() - self._last_request)))
        self._last_request = monotonic()
        self._requests += 1

    def _history(self, start, end):
        cursor, last = _stamp(start), _stamp(end)
        if not cursor or not last or cursor > last:
            raise ValueError("控制台巡检窗口无效")
        result = {}
        while cursor <= last:
            right = min(last, cursor + timedelta(days=5) - timedelta(seconds=1))
            bounds = cursor.strftime(_FORMAT), right.strftime(_FORMAT)
            applications = list(self._session.iter_application_history(*bounds, self._budget))
            tasks = {}
            if applications:
                tasks = {t["taskUuid"]: t for t in self._session.iter_task_history(*bounds, self._budget)}
            for row in applications:
                job = _job(row, tasks)
                if job["jobUuid"] in result:
                    raise ValueError("控制台历史窗口出现重复执行 ID")
                result[job["jobUuid"]] = job
            cursor = right + timedelta(seconds=1)
        self._index.update(result)
        return list(result.values())

    def list_jobs(self, begin, end, full=True, size=100):
        def by_api(client):
            rows = client.list_jobs(begin, end, full=full, size=size)
            self.last_list_pages = getattr(client, "last_list_pages", 0)
            return rows

        def by_plugin():
            rows = self._history(begin, end)
            self.last_list_pages = self._requests
            return rows

        return self._read(by_plugin, by_api)

    def scheduled_instance(self, begin, end, plan, scene, uid):
        """Read the original task and its application in one opted-in console context."""
        if self.mode != "plugin":
            raise ValueError("只读历史核对必须使用已授权的插件")

        deadline = monotonic() + 22

        def read():
            self._bridge.retry_until = deadline
            tasks = [t for t in self._session.iter_task_history(begin, end, self._budget, plan_ids=(plan,))
                     if t["taskUuid"] == scene]
            if len(tasks) != 1:
                return None
            runs = [r for r in self._session.iter_application_history(begin, end, self._budget)
                    if r["jobUuid"] == uid]
            if len(runs) != 1 or runs[0].get("sceneInstUuid") != scene:
                return None
            return tasks[0], runs[0]

        return self._read(read, None)

    def query_job(self, uid):
        def find():
            if uid not in self._index:
                instant = _stamp(self._dates.get(uid)) or datetime.now(_TZ).replace(tzinfo=None)
                day = instant.date().isoformat()
                if day not in self._days:
                    self._days.add(day)
                    self._history(day + " 00:00:00", day + " 23:59:59")
            if uid not in self._index:
                raise ValueError("当日控制台历史未确认该执行 ID")
            return dict(self._index[uid])

        return self._read(find, lambda client: client.query_job(uid))

    def download_screenshot(self, url, uid):
        if self._api is None:
            raise ValueError("插件只读模式不传递截图下载链接")
        return self._api.download_screenshot(url, uid)


@contextmanager
def patrol_client(settings, api_factory, link=None):
    mode = connection_mode(settings)
    if mode == "key" and not link:
        yield api_factory()
        return
    client = PatrolClient(mode, api_factory, link)
    if link and mode != "key":
        link.reserve()
    try:
        if mode == "key":
            client._api = api_factory()
        yield client
    finally:
        try:
            client.close()
        finally:
            if link:
                link.release()
