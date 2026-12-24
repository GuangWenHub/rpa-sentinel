"""Read-only execution checks for accepted Web actions. Never dispatch or change handling."""
from __future__ import annotations

from collections import defaultdict
import json
import sqlite3
import threading
from time import monotonic

from . import storage
from .web_records import _millis, iter_executions
from .yingdao import status_cn


SCHEMA = """
CREATE TABLE IF NOT EXISTS action_results (
    ticket TEXT PRIMARY KEY, target TEXT NOT NULL, sent INTEGER NOT NULL, receipt INTEGER NOT NULL,
    app TEXT NOT NULL, original_start INTEGER NOT NULL, original_end INTEGER NOT NULL,
    phase TEXT NOT NULL DEFAULT '', started INTEGER NOT NULL DEFAULT 0,
    ended INTEGER NOT NULL DEFAULT 0, checked INTEGER NOT NULL DEFAULT 0
);
"""
_OPEN_END = 10**15
_FINAL = {"完成", "异常", "已停止"}
_LIVE = {"等待调度", "运行中", "停止中"}
_RETRY = {"retry", "idle"}
_LABEL = {"完成": "运行成功", "异常": "运行失败"}
_UNVERIFIED = "未能唯一对应本次提交，无法确认运行结果。"


def bind(db, ticket, target, sent, before, receipt=None):
    db.execute("""INSERT OR IGNORE INTO action_results
        (ticket,target,sent,receipt,app,original_start,original_end) VALUES (?,?,?,?,?,?,?)""",
        (ticket, target, sent, receipt or sent, before.get("robotUuid") or "",
         _millis(before.get("startTime")), _millis(before.get("endTime"))))


def _history():
    by_id = defaultdict(list)
    path = storage.DATA_DIR / "retry_chains.json"
    chains = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    for chain in chains.values():
        for h in chain.get("history", []):
            submitted = _millis(h.get("submitted_at"))
            if submitted and h.get("job_uuid"):
                by_id[h["job_uuid"]].append((submitted, h.get("mode"), h.get("new_job_uuid")))
    for entries in by_id.values():
        entries.sort(key=lambda h: h[0])
    return by_id


def _legacy(item, history, until):
    # Idle requests may wait hours. Their creation time is NOT submission time.
    uid, kind, due = item["uid"], item["kind"], item["due"]
    if kind in _RETRY:
        limit = item["created"] + 86400000 if kind == "idle" else due + 90000
        hits = [(new or uid, at) for at, mode, new in history[uid]
                if mode == "manual" and due <= at < min(until, limit + 60000)]
        return hits[0] if len(hits) == 1 else None
    if kind == "stop":
        return uid, due
    prefix = "已受理独立执行，执行 ID "
    if kind == "again" and item["note"].startswith(prefix):
        target = item["note"][len(prefix):]
        if target and target != uid and len(target) <= 200 and not any(c.isspace() for c in target):
            return target, due


def _candidate(job, item, result, until, times=None):
    """Return a verified phase inside this ticket's window, or no evidence."""
    if job.get("jobUuid") != result["target"]:
        return
    if result["app"] and job.get("robotUuid") and job["robotUuid"] != result["app"]:
        return
    phase = status_cn(job.get("status"))
    start, end = times or (_millis(job.get("startTime")), _millis(job.get("endTime")))
    same = result["target"] == item["uid"]
    lower = result["sent"] // 1000 * 1000
    if times is None and ((job.get("startTime") and not start) or (job.get("endTime") and not end)):
        return
    if phase not in _LIVE | _FINAL or (start and end and end < start):
        return
    if item["kind"] == "stop":
        # A stop refers to an execution already running at the time of submission.
        if result["original_start"] and start and start != result["original_start"]:
            return
        if (not result["original_start"] and start > result["sent"]) or (end and end < lower):
            return
    elif same:
        if start and (start < lower or start == result["original_start"]):
            return
        if end and (end < lower or end == result["original_end"]):
            return
        if not start and phase in _FINAL:
            # A stale error with no timestamps is not the outcome of a retry.
            if not end and not (result["phase"] == "等待调度" and phase == "异常"
                                and str(job.get("remark") or "").startswith("任务等待运行超时")):
                return
        if phase in ("运行中", "停止中") and not start:
            return
    elif (start and start < lower) or (end and end < lower):
        return
    if phase in _LIVE and (end or until < _OPEN_END):
        return
    if max(start, end) >= until or (until < _OPEN_END and not end):
        return
    if result["started"] and start != result["started"]:
        return
    if result["phase"] in ("运行中", "停止中") and phase == "等待调度":
        return
    return phase, start, end


def _observations(job):
    for event in job.get("failureEvents") or []:
        start, end = event.get("start"), event.get("end")
        if type(start) is int and type(end) is int and 0 < start <= end < 10**14:
            yield "异常", start, end
    yield status_cn(job.get("status")), _millis(job.get("startTime")), _millis(job.get("endTime"))


def _display(result, warning=""):
    phase = result["phase"]
    return {"status": _LABEL.get(phase, phase or "待回传"),
            "sent": result["sent"], "start": result["started"], "end": result["ended"],
            "target": result["target"], "warning": warning, "active": phase not in _FINAL}


class Results:
    def __init__(self):
        self.lock = threading.Lock()
        self.key = None
        self.local = {}

    def _snapshot(self, targets):
        path = storage.DATA_DIR / "run_records.json"
        if not path.exists() or not targets:
            return {}
        stat = path.stat()
        key = (path, stat.st_mtime_ns, stat.st_size, frozenset(targets))
        if not (self.key and key[:3] == self.key[:3] and key[3] <= self.key[3]):
            selected = {}
            for job in iter_executions():
                if job.get("jobUuid") in targets:
                    uid = job["jobUuid"]
                    if uid in selected:
                        selected[uid] = (None, [])
                    else:
                        selected[uid] = (job.get("robotUuid"), list(_observations(job)))
            self.local, self.key = selected, key
        return self.local

    def read(self, db, items, refresh, client_factory, now):
        if not any(i["state"] == "accepted" for i in items):
            return
        for i in items:
            i.pop("execution", None)
        with self.lock:
            try:
                self._read(db, items, refresh, client_factory, now)
            except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError, sqlite3.Error):
                for i in items:
                    if i["state"] == "accepted" and "execution" not in i:
                        i["execution"] = {"status": "待核实", "warning": "本机执行证据读取失败，请刷新记录。"}

    def _read(self, db, items, refresh, client_factory, now):
        upper = defaultdict(lambda: _OPEN_END)
        pending = []
        saved = {r["ticket"]: dict(r) for r in db.execute(
            "SELECT * FROM action_results WHERE ticket IN (" + ",".join("?" for _ in items) + ")",
            [i["ticket"] for i in items])}
        # Confirmed outcomes are self-contained, even if newer logs are unavailable.
        for i in items:
            result = saved.get(i["ticket"])
            if i["state"] == "accepted" and result and result["phase"] in _FINAL:
                i["execution"] = _display(result)
        if all(i["state"] != "accepted" or "execution" in i for i in items):
            return
        history = _history()
        for i in sorted(items, key=lambda i: i["created"], reverse=True):
            uid, ticket = i["uid"], i["ticket"]
            if i["state"] != "accepted":
                continue
            until = upper[uid]
            if i["kind"] in _RETRY:
                upper[uid] = i["created"]
            if "execution" in i:
                continue
            result = saved.get(ticket)
            if not result:
                pair = _legacy(i, history, until)
                if not pair:
                    i["execution"] = {"status": "待核实", "warning": _UNVERIFIED}
                    continue
                target, sent = pair
                result = dict(ticket=ticket, target=target, sent=sent, app="", original_start=0,
                              original_end=0, phase="", started=0, ended=0, checked=0)
            # The next retry (including an automatic one) ends this ticket's window.
            for at, mode, new in history[result["target"]]:
                if at > result.get("receipt", result["sent"]):
                    until = min(until, at // 1000 * 1000)
                    break
            pending.append((i, result, until))
        try:
            local = self._snapshot({r["target"] for _, r, _ in pending if r["phase"] not in _FINAL})
        except (OSError, ValueError, RuntimeError):
            local = {}
        # Bound detail lookups per visible refresh. Oldest check first so
        # slow or unavailable jobs do not starve subsequent submissions.
        client, budget, deadline = None, 4, monotonic() + 5
        for item, result, until in sorted(pending, key=lambda entry: entry[1]["checked"]):
            target = result["target"]
            phase = result["phase"]
            warning = ""
            found = None
            if phase not in _FINAL and target in local:
                app, observations = local[target]
                for status, start, end in observations:
                    candidate = _candidate({"jobUuid": target, "robotUuid": app, "status": status},
                                           item, result, until, (start, end))
                    if candidate and (candidate[0] in _FINAL or not phase or (candidate[0] != phase and phase != "停止中")):
                        found = candidate
                        break
            if phase not in _FINAL and not (found and found[0] in _FINAL):
                if until < _OPEN_END:
                    item["execution"] = {"status": "待核实", "active": False, "sent": result["sent"], "target": target,
                                         "warning": "已有后续重试，本次缺少可核实的结束记录。"}
                    continue
                elif refresh and budget and monotonic() < deadline:
                    budget -= 1
                    try:
                        client = client or client_factory()
                        detail = client.query_job(target)
                        remote = _candidate(detail, item, result, until)
                        if remote:
                            found = remote
                        else:
                            warning = "影刀暂未返回可匹配本次操作的执行结果。"
                    except Exception:
                        warning = "影刀详情读取失败，保留上次核实结果。"
                        budget = 0
            if found or warning:
                if found:
                    result["phase"], result["started"], result["ended"] = found
                result["checked"] = now
                with db:
                    bind(db, item["ticket"], target, result["sent"], {})
                    db.execute("""UPDATE action_results SET phase=?,started=?,ended=?,checked=? WHERE ticket=?""",
                               (result["phase"], result["started"], result["ended"], now, item["ticket"]))
            item["execution"] = _display(result, warning)
