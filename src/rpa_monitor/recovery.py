from __future__ import annotations

from datetime import datetime
import time

SUCCESS_STATUSES = {"finish", "finished", "success", "completed"}
QUERY_LIMIT = 10
QUERY_BUDGET_SECONDS = 60


def is_pending(record: dict) -> bool:
    return not record.get("resolved") and record.get("handlingStatus", "pending") == "pending"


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


def reconcile_pending(anomalies: list[dict], incoming: list[dict], chains: dict, client) -> tuple[list[dict], dict]:
    """Only fresh API observations may resolve an exact job or a known retry chain."""
    fresh = {str(job.get("jobUuid")): job for job in incoming if job.get("jobUuid") and job.get("status")}
    observations = []
    stats = {"queried": 0, "queryFailed": 0, "resolved": 0, "deferred": 0}
    started = time.monotonic()
    pending = sorted((r for r in anomalies if is_pending(r)), key=lambda r: (r.get("lastRecoveryCheckAt", ""), str(r.get("job", {}).get("jobUuid", ""))))
    for record in pending:
        original_id = str(record.get("job", {}).get("jobUuid") or "")
        if not original_id:
            continue
        target, association = retry_target(original_id, chains)
        if not target:
            record["recoveryCheckState"] = association
            continue
        if target not in fresh:
            if stats["queried"] >= QUERY_LIMIT or time.monotonic() - started >= QUERY_BUDGET_SECONDS:
                stats["deferred"] += 1
                continue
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
        job = fresh[target]
        checked_at = datetime.now().astimezone().isoformat()
        record["lastRecoveryCheckAt"] = checked_at
        record["recoveryCheckState"] = "checked"
        # Keep the original error job, screenshots and analysis unchanged.
        record["latestExecution"] = {k: job.get(k) for k in ("jobUuid", "status", "startTime", "endTime", "updateTime")}
        if str(job.get("status", "")).lower() in SUCCESS_STATUSES:
            record.update({"handlingStatus": "resolved", "resolved": True,
                           "handlingUpdatedAt": checked_at,
                           "resolution": {"source": "scan", "reason": "巡检确认重试成功",
                                          "association": association, "originalJobUuid": original_id,
                                          "successJobUuid": target, "completedAt": job.get("endTime", ""),
                                          "confirmedAt": checked_at}})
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
