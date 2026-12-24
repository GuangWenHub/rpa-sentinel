"""Bounded rechecks of error/stopped execution snapshots, independent of handling.

This updates current state only. Original failure evidence, anomaly disposition,
recycle membership and the incremental discovery checkpoint are not rewritten.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone

from .config import load_settings
from .execution_history import retain_failure
from .failure_timeline import preserve
from .rules import normalize_job, is_loop_task, task_name
from .storage import anomaly_transaction, operation_lock, read_json, record_diagnostic, write_json
from .yingdao import YingdaoClient, status_cn, without_image_links

BATCH_SIZE = 50
TIME_BUDGET_SECONDS = 20
RECHECK_HOURS = 6
AUTO_LOOKBACK_DAYS = 35
STATE_FILE = "terminal_recheck.json"
BEIJING = timezone(timedelta(hours=8))
IDENTITY = {"jobUuid", "taskName", "triggerTime", "robotName", "robotUuid", "scheduleUuid"}
CURRENT_FIELDS = ("status", "startTime", "endTime", "updateTime")


def _day(raw):
    try:
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return (value.astimezone(BEIJING) if value.tzinfo else value).date().isoformat()
    except (ValueError, TypeError): return ""


def _time(raw):
    try:
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        return value.astimezone(BEIJING) if value.tzinfo else value.replace(tzinfo=BEIJING)
    except (ValueError, TypeError): return datetime.min.replace(tzinfo=BEIJING)


def _version(job):
    return tuple(job.get(key) for key in (*CURRENT_FIELDS, "currentStateEvidence"))


def _source(client):
    return "console/history" if getattr(client, "source", None) == "plugin" else "job/query"


def merge_current(original, detail, checked_at, *, source="job/query"):
    """Details often omit schedule identity. Never substitute a rerun date/name."""
    evidence = retain_failure(original, detail)
    if evidence and not original.get("firstFailure") and status_cn(original.get("status")) != "异常":
        evidence["source"] = source; evidence["observedAt"] = checked_at
    result = dict(original)
    result.update({key: value for key, value in detail.items()
                   if key not in IDENTITY and key not in ("firstFailure", "executionTracking", "currentStateEvidence")})
    for key in IDENTITY:
        if not result.get(key) and detail.get(key): result[key] = detail[key]
    if evidence: result["firstFailure"] = evidence
    result["statusCn"] = status_cn(detail["status"])
    result["currentStateEvidence"] = {"source": source, "checkedAt": checked_at,
                                      "jobUuid": str(detail["jobUuid"]),
                                      "previousStatus": original.get("status"),
                                      **{key: detail.get(key) for key in CURRENT_FIELDS}}
    result["executionTracking"] = {**result.get("executionTracking", {}),
        "pending": result["statusCn"] not in ("完成", "异常", "已停止"),
        "state": "terminal" if result["statusCn"] in ("完成", "异常", "已停止") else "watching",
        "lastCheckedAt": checked_at}
    without_image_links(result)
    return normalize_job(preserve(original, detail, result))


def sync_terminal_states(client=None, *, start=None, end=None, now=None, skip_ids=()):
    """One rate-limited batch; explicit dates extend the automatic 35-day window."""
    now = now or datetime.now(BEIJING)
    now = now.astimezone(BEIJING) if now.tzinfo else now.replace(tzinfo=BEIJING)
    start = date.fromisoformat(start).isoformat() if start else (now.date() - timedelta(days=AUTO_LOOKBACK_DAYS - 1)).isoformat()
    end = date.fromisoformat(end).isoformat() if end else now.date().isoformat()
    if start > end: raise ValueError("开始日期不能晚于结束日期")
    with operation_lock("execution_sync") as acquired:
        if not acquired: return {"ok": True, "skipped": "busy", "queried": 0}
        with anomaly_transaction():
            snapshot = {str(job["jobUuid"]): job for job in read_json("run_records.json", []) if job.get("jobUuid")}
            state = read_json(STATE_FILE, {}); checks = state.get("checks", {})
        eligible = {uid: job for uid, job in snapshot.items()
                    if status_cn(job.get("status")) in ("异常", "已停止")
                    and start <= _day(job.get("triggerTime") or job.get("startTime")) <= end}
        skipped = set(skip_ids)
        due = [uid for uid in eligible if uid not in skipped and _time(checks.get(uid, {}).get("nextCheckAt")) <= now]
        # Oldest unverified observations first. Within that tier, non-loop tasks
        # precede loops; repeated failures cannot starve unseen IDs.
        loop_task_names = load_settings()["loop_task_names"]
        due.sort(key=lambda uid: (_time(checks.get(uid, {}).get("lastAttemptAt")),
                                 is_loop_task(task_name(eligible[uid]), loop_task_names),
                                 str(eligible[uid].get("triggerTime") or ""), uid))
        selected = due[:BATCH_SIZE]
        result = {"ok": True, "source": _source(client), "start": start, "end": end,
                  "eligible": len(eligible), "due": len(due), "queried": 0, "queryFailed": 0,
                  "updated": 0, "changed": 0, "conflicts": 0, "reused": len(set(eligible) & skipped),
                  "deferred": len(due), "batchLimit": BATCH_SIZE, "updatedAt": now.isoformat()}
        observations = {}; updates = {}; began = time.monotonic()
        client = client or (YingdaoClient() if selected else None)
        for uid in selected:
            if time.monotonic() - began >= TIME_BUDGET_SECONDS: break
            result["queried"] += 1
            check = {**checks.get(uid, {}), "lastAttemptAt": now.isoformat(), "source": _source(client)}
            try:
                detail = client.query_job(uid)
                if (not isinstance(detail, dict) or str(detail.get("jobUuid") or "") != uid
                        or status_cn(detail.get("status")) not in ("完成", "异常", "已停止", "运行中", "等待调度", "停止中")):
                    raise ValueError("Unconfirmed execution response")
                observations[uid] = merge_current(snapshot[uid], detail, now.isoformat(), source=_source(client))
                check.update({"lastConfirmedAt": now.isoformat(), "consecutiveFailures": 0, "state": "confirmed",
                              "confirmedStatus": detail["status"], "nextCheckAt": (now + timedelta(hours=RECHECK_HOURS)).isoformat()})
            except Exception as error:
                failures = int(check.get("consecutiveFailures", 0)) + 1
                check.update({"state": "query_failed", "consecutiveFailures": failures, "errorType": type(error).__name__,
                              "nextCheckAt": (now + timedelta(minutes=min(1440, 10 * 2 ** min(failures - 1, 8)))).isoformat()})
                result["queryFailed"] += 1
            check["source"] = _source(client)
            if check["source"] != result["source"]:
                result["source"] = "mixed" if updates else check["source"]
            updates[uid] = check
        if not updates:
            return result
        with anomaly_transaction():
            current = read_json("run_records.json", []); merged = []
            present = {str(job.get("jobUuid")) for job in current}
            for job in current:
                uid = str(job.get("jobUuid") or "")
                if uid in observations:
                    if _version(job) != _version(snapshot[uid]):
                        result["conflicts"] += 1
                        updates[uid].update({"state": "concurrent_update", "nextCheckAt": now.isoformat()})
                    else:
                        # Merge against current identity/flags rather than the old
                        # snapshot; only current execution fields are refreshed.
                        new = merge_current(job, observations[uid], now.isoformat(), source=updates[uid]["source"])
                        result["updated"] += 1
                        result["changed"] += status_cn(job.get("status")) != status_cn(new.get("status"))
                        job = new
                merged.append(job)
            result["conflicts"] += len(set(observations) - present)
            if result["updated"]: write_json("run_records.json", merged)
            # Save queue progress only after the execution cache is safely saved.
            live = read_json(STATE_FILE, {}); live.setdefault("checks", {}).update(updates)
            result["deferred"] = len(due) - result["queried"] + result["conflicts"]
            live["summary"] = result
            try:
                write_json(STATE_FILE, live)
            except OSError as exc:
                # Current records were already committed. A cooling-down
                # checkpoint failure must not undo or hide those updates.
                result["checkpointSaved"] = False
                result["diagnosticId"] = record_diagnostic("terminal-sync:checkpoint", exc)
        return result
