"""Local presentation state. Cached projections are never an input to patrols or writes."""
from __future__ import annotations

from contextlib import closing, contextmanager
import hashlib
import json
import re
import sqlite3
import threading
import time
import zlib
from datetime import date

from . import config, resources, statistics, storage

_DB = "web_views.sqlite3"
_SCHEMA = """CREATE TABLE IF NOT EXISTS ui (
 scope TEXT, category TEXT, name TEXT, stamp INTEGER, payload BLOB,
 PRIMARY KEY(scope,category,name));"""
GROUPS = ("pages", "profile", "statistics")
_SNAPSHOTS = {"records", "overview", "stats", "feishu", "robots"}
ROUTES = {"ui-pref", "cache-preview", "cache-clear"}


def _pack(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False).encode()


def _hash(obj):
    return hashlib.sha256(_pack(obj)).hexdigest()


def _scope():
    # No service secrets in the local DB. Segregate views after a tenant change.
    return _hash([config.env(k) for k in ("YINGDAO_API_BASE_URL", "YINGDAO_ACCESS_KEY_ID",
                                           "YINGDAO_ROSTER_CALENDAR_ID")])


def _valid_pref(k, v):
    if k in ("dark", "mini", "excludeLoop", "excludeAdvanced"):
        return type(v) is bool
    if k in ("issueColumns", "runColumns"):
        return isinstance(v, list) and len(v) <= 4 and all(isinstance(i, str) and i in "0123" and len(i) == 1 for i in v)
    if k == "trendDays":
        return isinstance(v, list) and 0 < len(v) <= 7 and all(type(i) is int and 0 <= i <= 6 for i in v)
    if k in ("statsOrder", "statsUnit"):
        return type(v) is int and 0 <= v <= (1 if k == "statsOrder" else 2)
    if k == "lastRead":
        return isinstance(v, str) and re.fullmatch(r"[0-9T.:+ -]{0,40}", v) is not None
    if k == "resourceHours":
        return type(v) is int and v in resources.WINDOWS
    if k == "scope":
        return isinstance(v, dict) and set(v) == {"excludeLoop", "excludeAdvanced"} and all(type(x) is bool for x in v.values())
    if k == "statsQuery":
        if not isinstance(v, dict) or set(v) != {"mode", "start", "end", "selected"}:
            return False
        try:
            span = (date.fromisoformat(v["end"]) - date.fromisoformat(v["start"])).days
        except (TypeError, ValueError):
            return False
        names = v["selected"]
        return (type(v["mode"]) is int and 0 <= v["mode"] <= 2 and 0 <= span <= 3660 and
                isinstance(names, list) and len(names) <= 5000 and all(isinstance(n, str) and
                0 < len(n) <= 1024 and not re.search(r"[\r\n\x00]", n) for n in names))
    return False


class LocalViews:
    def __init__(self):
        self.lock = threading.RLock()
        self.epoch = 0
        self.problem = ""
        try:
            self.scope = _scope()
        except (OSError, ValueError):
            self.scope = "unavailable"

    def refresh_scope(self):
        scope = _scope()
        with self.lock:
            if self.scope != scope:
                self.epoch += 1
                self.scope = scope

    @contextmanager
    def _db(self):
        with self.lock, closing(sqlite3.connect(storage.DATA_DIR / _DB, timeout=3)) as db, db:
            db.execute(_SCHEMA)
            yield db

    def _put(self, group, name, value):
        payload = _pack(value)
        if len(payload) > 8 * 1024 * 1024:
            return
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO ui VALUES (?,?,?,?,?)",
                       (self.scope, group, name, time.time_ns(), zlib.compress(payload, 1)))

    def _load(self, group):
        with self._db() as db:
            rows = db.execute("SELECT name,payload FROM ui WHERE scope=? AND category=?",
                              (self.scope, group)).fetchall()
        result = {}
        for name, blob in rows:
            try:
                result[name] = json.loads(zlib.decompress(blob))
            except (ValueError, zlib.error, TypeError):
                self.problem = "部分本机展示缓存损坏，已跳过。可在巡检设置清除展示缓存。"
        return result

    def bootstrap(self):
        try:
            with self.lock:
                prefs = {k: v for k, v in self._load("prefs").items() if _valid_pref(k, v)}
                views = [snap for key in GROUPS for snap in self._load(key).values()
                         if isinstance(snap, dict) and snap.get("route") in _SNAPSHOTS]
                return {"prefs": prefs, "views": views, "epoch": self.epoch}
        except (sqlite3.Error, OSError):
            self.problem = "本机展示缓存不可用，正在直接读取。"
            return {"prefs": {}, "views": [], "epoch": self.epoch}

    def last_read(self, source=None):
        """Persist only successful channel and timestamp within this local profile."""
        try:
            if source in ("key", "fallback", "plugin"):
                at = time.time()
                self._put("connection", "last", {"source": source, "at": at})
                return source, at
            item = self._load("connection").get("last")
            if (isinstance(item, dict) and item.get("source") in ("key", "fallback", "plugin")
                    and type(item.get("at")) in (int, float) and 0 < item["at"] < 1e11):
                return item["source"], item["at"]
        except (sqlite3.Error, OSError, TypeError, ValueError):
            self.problem = "最近一次读取来源未能在本机保存或恢复。"
            if source:
                return source, time.time()
        return "", 0

    def events(self, new=()):
        try:
            with self.lock:
                previous = self._load("history").get("alerts", [])
                events = [*new, *previous][:100]
                if new:
                    self._put("history", "alerts", events)
                return events
        except (sqlite3.Error, OSError, TypeError):
            self.problem = "提醒记录暂时无法在本机读写。"
            return list(new)

    def remember(self, route, body, value, epoch):
        """At most one last successful projection per page, one per records tab."""
        if route not in _SNAPSHOTS or not isinstance(value, dict) or (value.get("error") and not (route == "feishu" and value.get("name"))):
            return
        group, name, query = "pages", route, {}
        if route == "records":
            if body.get("id") or body.get("q") or body.get("offset") or body.get("slot") is not None:
                return
            name = str(body.get("view"))
            if name not in ("attention", "runs", "errors", "recycle"):
                return
            query = {k: body[k] for k in ("view", "state", "mark", "date", "robot", "advanced", "limit", "byFailure",
                                           "excludeAdvanced", "excludeLoop", "offset", "q") if k in body}
        elif route == "overview":
            query = {k: bool(body[k]) for k in ("excludeAdvanced", "excludeLoop") if k in body}
        elif route == "stats":
            group = "statistics"
            query = {k: body[k] for k in ("start", "end", "selected") if k in body}
            value = {k: v for k, v in value.items() if k not in ("detailId", "revision")}
        elif route == "feishu":
            group = "profile"
            value = {k: value[k] for k in ("name", "version", "month", "days", "calendar", "avatar", "error") if k in value}
        try:
            with self.lock:
                if epoch != self.epoch:
                    return
                self._put(group, name, {"route": route, "query": query, "value": value, "at": int(time.time()*1000)})
        except (sqlite3.Error, OSError, ValueError, TypeError):
            self.problem = "本机展示缓存写入失败，已保留当前查询结果。"

    def _preview(self, db, groups):
        summary = {}
        for kind in groups:
            rows = db.execute("SELECT name,stamp,length(payload) FROM ui WHERE category=? ORDER BY scope,name",
                              (kind,)).fetchall()
            stats = statistics.clear_cache() if kind == "statistics" else {}
            summary[kind] = {"count": len(rows) + stats.get("count", 0),
                             "version": _hash(rows), "statsVersion": stats.get("version", "")}
        return summary

    def handle(self, route, body):
        if route == "ui-pref":
            name, val = body.get("name"), body.get("value")
            if not isinstance(name, str) or not _valid_pref(name, val):
                raise ValueError("无法保存该偏好设置")
            self._put("prefs", name, val)
            return {"saved": True}
        groups = body.get("groups", list(GROUPS))
        if not isinstance(groups, list) or not groups or any(k not in GROUPS for k in groups):
            raise ValueError("请选择可清理的缓存")
        with self._db() as db:
            preview = self._preview(db, groups)
            if route == "cache-preview":
                return {"groups": preview}
            if route != "cache-clear" or body.get("confirm") is not True or body.get("preview") != preview:
                raise ValueError("缓存已变化，请重新预览清理范围")
            if "statistics" in groups:
                statistics.clear_cache(preview["statistics"]["statsVersion"])
            db.executemany("DELETE FROM ui WHERE category=?", [(k,) for k in groups])
            if "statistics" in groups:
                statistics.forget_samples()
            self.epoch += 1
            self.problem = ""
            return {"cleared": sum(item["count"] for item in preview.values()), "epoch": self.epoch}
