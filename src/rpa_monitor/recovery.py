from __future__ import annotations

from datetime import datetime
from .config import recovery_batch_size
from .failure_timeline import add, observation

SUCCESS_STATUSES = {"finish", "finished", "success", "completed"}


def is_pending(record: dict, *, include_unfocused: bool = False) -> bool:
    return (include_unfocused or bool(record.get("needsAttention"))) and not record.get("resolved") and record.get("handlingStatus") in (None, "", "pending")


def handling_version(record: dict) -> tuple:
    return (record.get("handlingStatus", "pending"), bool(record.get("resolved")), record.get("handlingUpdatedAt"))


def retry_target(job_uuid: str, chains: dict) -> tuple[str, str]:
    targets = set()
    for root, chain in chains.items():
        history = chain.get("history", [])
        members = {root, chain.get("current_job_uuid")}
        for attempt in history:
            members.update((attempt.get("job_uuid"), attempt.get("new_job_uuid")))
        if job_uuid in members and history:
            latest = history[-1]
            target = latest.get("new_job_uuid") or latest.get("job_uuid")
            if target:
                targets.add(str(target))
    if len(targets) > 1:
        return "", "ambiguous_chain"
    if targets:
        return targets.pop(), "retry_chain"
    return job_uuid, "same_job"


def _occurrence_key(record: dict) -> tuple:
    raw = record.get("job", {}).get("triggerTime") or record.get("firstSeenAt") or ""
    try:
        timestamp = datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, OverflowError):
        timestamp = float("-inf")
    return timestamp, str(record.get("job", {}).get("jobUuid") or "")


def recovery_batch(anomalies: list[dict], queue: dict, full: bool = False, batch_size: int = 50) -> tuple[list[dict], int]:
    """Freeze each newest-first cycle so new anomalies cannot starve older ones."""
    limit = recovery_batch_size(batch_size)
    pending = sorted((r for r in anomalies if is_pending(r, include_unfocused=full)
                      and r.get("job", {}).get("jobUuid")), key=_occurrence_key, reverse=True)
    if full or len(pending) <= limit:
        queue["remaining"] = []
        return pending, len(pending)
    by_id = {str(r["job"]["jobUuid"]): r for r in pending}
    remaining = list(dict.fromkeys(uid for uid in queue.get("remaining", []) if uid in by_id))
    if not remaining:
        remaining = [str(r["job"]["jobUuid"]) for r in pending]
    selected, queue["remaining"] = remaining[:limit], remaining[limit:]
    return [by_id[uid] for uid in selected], len(pending)


def reconcile_pending(anomalies: list[dict], incoming: list[dict], chains: dict, client,
                      queue: dict | None = None, full: bool = False, source: str = "scan", batch_size: int = 50) -> tuple[list[dict], dict]:
    """Only fresh API observations may resolve an exact job or a known retry chain."""
    queue = queue if queue is not None else {}
    pending, total = recovery_batch(anomalies, queue, full, batch_size)
    fresh = {str(job.get("jobUuid")): job for job in incoming if job.get("jobUuid") and job.get("status")}
    observations = []
    stats = {"eligible": total, "checked": 0, "queried": 0, "queryFailed": 0, "resolved": 0, "deferred": total - len(pending)}
    for record in pending:
        original_id = str(record["job"]["jobUuid"])
        target, association = retry_target(original_id, chains)
        if not target:
            record["recoveryCheckState"] = association
            continue
        if target not in fresh:
            stats["queried"] += 1
            record["lastRecoveryCheckAt"] = datetime.now().astimezone().isoformat()
            try:
                job = client.query_job(target)
                if str(job.get("jobUuid") or "") != target or not job.get("status"):
                    raise ValueError("Invalid job detail")
                fresh[target] = job
                observations.append(job)
            except Exception:
                record["recoveryCheckState"] = "query_failed"
                stats["queryFailed"] += 1
                continue
        stats["checked"] += 1
        job = fresh[target]
        checked_at = datetime.now().astimezone().isoformat()
        record["lastRecoveryCheckAt"] = checked_at
        record["recoveryCheckState"] = "checked"
        # Keep the original error job, screenshots and analysis unchanged.
        record["latestExecution"] = {k: job.get(k) for k in ("jobUuid", "status", "startTime", "endTime", "updateTime")}
        if str(job.get("status", "")).lower() in SUCCESS_STATUSES:
            record.update({"handlingStatus": "resolved", "resolved": True,
                           "handlingUpdatedAt": checked_at,
                           "resolution": {"source": source, "reason": "手动同步确认重试成功" if source == "manual_sync" else "巡检确认重试成功",
                                          "association": association, "originalJobUuid": original_id,
                                          "successJobUuid": target, "completedAt": job.get("endTime", ""),
                                          "confirmedAt": checked_at}})
            stats["resolved"] += 1
    return observations, stats


def reconcile_console_retries(anomalies, chains, lookup, client):
    """Require explicit console lineage and confirm the exact child via OpenAPI."""
    pending = {row["job"]["jobUuid"]: row for row in anomalies
               if is_pending(row, include_unfocused=True) and row.get("job", {}).get("jobUuid")
               and retry_target(str(row["job"]["jobUuid"]), chains)[0] == str(row["job"]["jobUuid"])}
    links, state = lookup.find(row["job"] for row in pending.values())
    observations = []
    stats = {"state": state, "eligible": len(pending), "linked": len(links), "resolved": 0,
             "queryFailed": 0}
    # Local evidence does not depend on the latest child being readable.
    verified = getattr(lookup, "verified_children", None)
    if isinstance(verified, dict):
        for uid, children in verified.items():
            for child, failure in children.items():
                events = pending[uid].setdefault("consoleRetries", {}).setdefault(child, [])
                add(events, failure)
    for uid, evidence in links.items():
        record = pending[uid]
        retry_id = evidence["jobUuid"]
        try:
            job = client.query_job(retry_id)
            if (job.get("jobUuid") != retry_id or not job.get("status")
                    or job.get("robotUuid") != record["job"].get("robotUuid")):
                raise ValueError("Retry identity mismatch")
        except Exception:
            stats["queryFailed"] += 1
            continue
        checked_at = datetime.now().astimezone().isoformat()
        # Preserve verified child IDs even if the latest retry failed. These
        # display-only facts must never authorize a retry or change handling.
        related = record.setdefault("consoleRetries", {})
        failures = related.setdefault(retry_id, [])
        add(failures, observation(job, checked_at))
        observations.append(job)
        if str(job["status"]).lower() not in SUCCESS_STATUSES or not job.get("endTime"):
            continue
        record.update({
            "handlingStatus": "resolved", "resolved": True, "handlingUpdatedAt": checked_at,
            "lastRecoveryCheckAt": checked_at, "recoveryCheckState": "checked",
            "latestExecution": {k: job.get(k) for k in ("jobUuid", "status", "startTime", "endTime", "updateTime")},
            "resolution": {"source": "manual_sync", "reason": "控制台重试关联及成功结果已核对",
                           "association": "console_retry", "originalJobUuid": uid, "successJobUuid": retry_id,
                           "completedAt": job["endTime"], "confirmedAt": checked_at, "retryEvidence": evidence},
        })
        stats["resolved"] += 1
    return observations, stats


def merge_scan_anomalies(scanned: list[dict], snapshot: list[dict], current: list[dict], recycled_ids: set[str]) -> list[dict]:
    """Merge under the storage lock; preserve handling changes made during a scan."""
    before = {str(r.get("job", {}).get("jobUuid")): r for r in snapshot}
    latest = {str(r.get("job", {}).get("jobUuid")): r for r in current}
    result = dict(latest)
    for record in scanned:
        key = str(record.get("job", {}).get("jobUuid"))
        if key in recycled_ids or (key in before and key not in latest):
            continue
        old, live = before.get(key), latest.get(key)
        if old and live and handling_version(old) != handling_version(live):
            record = dict(record)
            for field in ("handlingStatus", "resolved", "handlingUpdatedAt", "resolution"):
                if field in live:
                    record[field] = live[field]
                else:
                    record.pop(field, None)
        result[key] = record
    return sorted(result.values(), key=lambda r: str(r.get("job", {}).get("triggerTime", "")), reverse=True)
