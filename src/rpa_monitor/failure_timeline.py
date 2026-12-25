"""Bounded failure observations for the local execution log, independent of statistics."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import hashlib
import json
import re

from .screenshots import screenshot_path, stored_reference
from .yingdao import status_cn

_SECRET = re.compile(
    r"""(?i)(?:authorization|(?:set-)?cookie|password|passwd|secret|token|api[ _-]?key|access[ _-]?key(?:[ _-]?id)?|口令|密码|密钥|令牌)["']?\s*[:=：].*"""
    r"|(?:Bearer|Basic)\s+\S+|(?:https?|postgres(?:ql)?|mysql)://\S+"
    r"|(?:[A-Za-z]:\\|\\\\)\S+|\b[A-Z0-9_+/=-]{24,}\b|\[(?:已遮盖|已脱敏)\]"
)


def _display(value, limit=350):
    if not isinstance(value, str):
        return ""
    text = _SECRET.sub("…", " ".join(value.replace("\0", "").split()))
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _millis(value):
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)
    except (AttributeError, TypeError, ValueError, OSError, OverflowError):
        return 0


def _clean(event):
    # Stored and incoming snapshots are both untrusted. Never copy a whole job.
    safe = {key: value for key in ("start", "end", "trigger", "seen", "round")
            if type(value := event.get(key)) is int and 0 < value < 10**14}
    for key, limit in (("summary", 650), ("robot", 100)):
        if text := _display(event.get(key), limit):
            safe[key] = text
    if previous := event.get("otherSummaries"):
        safe["otherSummaries"] = list(dict.fromkeys(_display(text, 650) for text in previous if isinstance(text, str)))
    if event.get("issue") is True:
        safe["issue"] = True
    if re.fullmatch("[a-f0-9]{24}", str(event.get("image") or "")):
        safe["image"] = event["image"]
    return safe


def _failure_text(job):
    """Keep a verified prefix out of the visible summary, never whitelist a whole line."""
    for key in ("issueSummary", "remark", "jobRemark", "message", "errorMessage", "errorMsg"):
        raw = job.get(key)
        if not isinstance(raw, str) or not raw.strip():
            continue
        text = raw.strip()
        prefix = re.match(r"^(?:【([a-f0-9-]{36})】|\[([a-f0-9-]{36})\])", text, re.I)
        if prefix:
            marker = prefix[1] or prefix[2]
            if (not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", marker, re.I)
                    or marker.lower() != str(job.get("jobUuid")).lower()):
                continue
            text = text[prefix.end():].strip()
        if text:
            safe = _display(text, 650)
            if safe and safe != "…":
                return safe
    return ""


def observation(job, seen=""):
    issue = job.get("executionIssue") == "subtask_not_executed"
    if not issue and status_cn(job.get("status") or job.get("statusCn")) != "异常":
        return None
    return _clean({"start": _millis(job.get("startTime")), "end": _millis(job.get("endTime")),
                   "trigger": _millis(job.get("triggerTime")), "seen": _millis(seen),
                   "summary": _failure_text(job),
                   "robot": job.get("robotClientName"), "issue": issue})


def _matches(old, new):
    if bool(old.get("issue")) != bool(new.get("issue")):
        return False
    # Two non-overlapping attempts can end in the very same second.
    for earlier, later in ((old, new), (new, old)):
        if (earlier.get("end") and later.get("start") and later["start"] > earlier["end"]
                and (not earlier.get("start") or earlier["start"] // 1000 != later["start"] // 1000)):
            return False
    # List and detail may use different timezone notation and subsecond precision.
    for key in ("end", "start"):
        if old.get(key) and new.get(key):
            return old[key] // 1000 == new[key] // 1000
    return old.get("round", 1) == new.get("round", 1)


def add(events, event, *, fresh=False):
    if event is None:
        return
    new = dict(event)
    # A retry can be reported as failed before its timestamps arrive.
    # Complete that observation unless a dated earlier attempt matches.
    if (not fresh and len(events) > 1 and "round" not in new
            and not (events[-1].get("start") or events[-1].get("end"))
            and not any(_matches(old, new) and any(old.get(k) and new.get(k) for k in ("start", "end"))
                        for old in events[:-1])):
        new["round"] = events[-1].get("round", len(events))
    for old in reversed(events):
        if not _matches(old, new):
            continue
        # A confirmed intervening run also separates two undated failures.
        if fresh and not any(old.get(k) and new.get(k) for k in ("start", "end")):
            break
        # Message differences alone do not establish another attempt. Retain
        # distinct descriptions together, so a later detail cannot be lost.
        messages = list(dict.fromkeys(filter(None, [
            *old.get("otherSummaries", []), old.get("summary"),
            *new.get("otherSummaries", []), new.get("summary"),
        ])))
        messages = [m for m in messages if not any(len(s) > len(m) and s.startswith(m) for s in messages)]
        if messages:
            old["summary"] = messages[-1]
        if len(messages) > 1:
            old["otherSummaries"] = messages[:-1]
        else:
            old.pop("otherSummaries", None)
        for key, value in new.items():
            if key not in ("summary", "otherSummaries") and not old.get(key):
                old[key] = value
        return
    if events:
        new["round"] = len(events) + 1
    events.append(new)


def events_of(job, fact=None, seen=""):
    """Prefer the observed sequence. Reconstruct only evidenced endpoints of old caches."""
    saved = job.get("failureEvents")
    events = []
    first = fact or job.get("firstFailure") or {}
    original = first.get("job") or {}
    if original.get("jobUuid") == job.get("jobUuid") and original:
        add(events, observation(original, first.get("observedAt")))
    if saved:
        current = observation(job, seen)
        for event in saved:
            clean = _clean(event)
            if (current and current.get("summary") and not clean.get("summary")
                    and all(current.get(k) and current[k] == clean.get(k) for k in ("start", "end"))):
                clean["summary"] = current["summary"]
            add(events, clean)
    else:
        add(events, observation(job, seen))
    return events


def preserve(old, incoming, result):
    """Called before list/detail overwrites, including intermediate page observations."""
    events = events_of(old)
    new = events_of(incoming) if incoming is not result else [observation(incoming)]
    resumed = status_cn(old.get("status")) in ("运行中", "等待调度", "停止中", "完成", "已停止")
    for event in new:
        if not event:
            continue
        if events and not resumed and not event.get("start") and not event.get("end"):
            event.setdefault("round", events[-1].get("round", 1))
        add(events, event, fresh=bool(events and resumed and not events[-1].get("issue")))
        resumed = False
    if events:
        # Merging a sparse retry into the same ID can inherit the last error.
        # Keep historical text only on its own event.
        prior, current = observation(old), observation(incoming)
        if current and ((prior and not _matches(prior, current)) or
                        (not prior and len(events) > 1 and not current.get("summary"))):
            for field in ("remark", "jobRemark", "message", "errorMessage", "errorMsg", "issueSummary"):
                if field in result and field not in incoming:
                    result[field] = ""
        for event in events:
            if not any(event.get(k) for k in ("start", "end", "seen")) and (
                    event.get("round", 1) > 1 or not event.get("trigger")):
                event["seen"] = int(datetime.now().timestamp() * 1000)
        result["failureEvents"] = events
    return result


def image_id(uid, event, index):
    seed = f"{uid}/{index}/{event.get('start')}/{event.get('end')}"
    return hashlib.sha256(seed.encode()).hexdigest()[:24]


def capture_image(client, job, detail, url):
    """Leave the first screenshot intact. Only a matching new failure owns a new file."""
    uid = job.get("jobUuid")
    events = job.get("failureEvents") or []
    current = observation(detail)
    if (not url or not events or not current or detail.get("jobUuid") != uid
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", str(uid))):
        return
    event = events[-1]
    if not current.get("start") and not current.get("end") and not event.get("start") and not event.get("end"):
        current["round"] = event.get("round", 1)
    if not _matches(event, current) or event.get("image"):
        return
    first = len(events) == 1
    if first and screenshot_path(job):
        return
    key = image_id(uid, event, len(events))
    try:
        path = client.download_screenshot(url, uid if first else f"failure_{key}")
        if path and first:
            job["screenshotPath"] = stored_reference(path, uid)
        elif path:
            event["image"] = key
    except Exception as exc:
        job["screenshotError"] = type(exc).__name__


def projection(job, *, fact=None, record=None, picture=False):
    """Small, sanitized input to the rebuildable index. No handling decisions here."""
    record = record or {}
    uid = job["jobUuid"]
    events = events_of(job, fact, record.get("firstSeenAt"))
    if picture and events:
        events[0]["primary"] = True
    links = {}
    for child, evidence in (record.get("consoleRetries") or {}).items():
        links[child] = [_clean(e) for e in evidence]
    latest = record.get("latestExecution") or {}
    if latest.get("jobUuid") == uid:
        add(events, observation(latest, record.get("lastRecoveryCheckAt")))
    result = record.get("resolution") or (fact or {}).get("recovery") or {}
    success = None
    if (result.get("originalJobUuid") == uid and result.get("confirmedAt")
            and (child := result.get("successJobUuid"))):
        success = {"id": child, "time": _millis(result.get("completedAt")) or _millis(result["confirmedAt"])}
    if not (events or links or success):
        return None
    return json.dumps({"events": events, "links": links, "success": success}, ensure_ascii=False)


def groups(parts, chains):
    """Connect explicit retry edges in both directions. Omit disputed children."""
    parents, children, failures = defaultdict(set), defaultdict(set), defaultdict(list)
    confirmed = {}

    def link(parent, child):
        if parent and child and parent != child:
            parents[child].add(parent)

    for chain in chains.values():
        for item in chain.get("history", []):
            link(item.get("job_uuid"), item.get("new_job_uuid"))
    extras = []
    for uid, raw in parts:
        part = json.loads(raw)
        for event in part["events"]:
            add(failures[uid], event)
        for child, evidence in part["links"].items():
            link(uid, child)
            extras.append((uid, child, evidence))
        if part["success"]:
            confirmed[uid] = part["success"]
    # A resolution can reference a distant descendant. Direct handoffs take
    # precedence, so a -> b -> c plus a resolved by c stays a single family.
    direct = set(parents)
    for uid, result in confirmed.items():
        if result["id"] not in direct:
            link(uid, result["id"])
    for uid, child, evidence in extras:
        if parents[child] == {uid}:
            for event in evidence:
                add(failures[child], event)
    for child, owners in parents.items():
        if len(owners) == 1:
            owner = next(iter(owners))
            children[owner].add(child)
            children[child].add(owner)

    visited = set()
    for root in failures:
        if root in visited:
            continue
        members, pending, items, successes = set(), [root], [], []
        while pending:
            uid = pending.pop()
            if uid in members:
                continue
            members.add(uid)
            pending.extend(children.get(uid, ()))
            if uid in confirmed:
                successes.append(confirmed[uid])
            for event in failures.get(uid, ()):
                order = ("end", "start", "seen", "trigger") if event.get("round", 1) > 1 else ("end", "start", "trigger", "seen")
                kind = next((k for k in order if event.get(k)), "")
                items.append({**event, "id": uid, "time": event.get(kind, 0), "timeKind": kind})
        visited.update(members)
        items.sort(key=lambda item: item["time"])
        if items:
            recovery = max((s for s in successes if s["id"] in members and s["time"] >= items[-1]["time"]),
                           key=lambda s: s["time"], default=None)
            yield root, members, items, recovery
