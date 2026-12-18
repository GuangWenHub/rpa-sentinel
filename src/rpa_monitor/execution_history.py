"""Sparse, durable evidence of failed execution IDs, independent of handling state.

One ID is one failure-bearing execution, not a reconstructed retry-attempt count.
No error text, screenshots, signed URLs or credentials are copied to this ledger.
"""
from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime

from .yingdao import status_cn

IDENTITY_FIELDS = ("jobUuid", "taskName", "robotName", "robotUuid", "scheduleUuid", "triggerTime", "startTime", "endTime", "status")
ORIGINAL_IDENTITY = ("taskName", "robotName", "robotUuid", "scheduleUuid", "triggerTime")


def _fill_identity(snapshot, known):
    if not snapshot or str(snapshot.get("job", {}).get("jobUuid") or "") != str(known.get("jobUuid") or ""): return snapshot
    for key in ORIGINAL_IDENTITY:
        if not snapshot["job"].get(key) and known.get(key):
            snapshot["job"][key] = known[key]
            fields = snapshot.setdefault("identityBackfilledFields", [])
            if key not in fields: fields.append(key)
    return snapshot


def failure_snapshot(job, source="run_records", observed_at=""):
    if not job.get("jobUuid") or status_cn(job.get("status")) != "异常": return None
    return {"job": {key: job[key] for key in IDENTITY_FIELDS if key in job},
            "source": source, "observedAt": observed_at}


def retain_failure(original, incoming):
    """Carry the earlier error through list/detail merges before status overwrites."""
    snapshot = deepcopy(original.get("firstFailure") or failure_snapshot(original)
                        or incoming.get("firstFailure") or failure_snapshot(incoming))
    return _fill_identity(_fill_identity(snapshot, original), incoming)


def collect_history(rows, anomalies=(), existing=None):
    facts = deepcopy(existing or {})
    # Anomaly snapshots carry the actual original trigger/name even when current
    # API detail omits them. A recovery flag alone is never evidence of failure.
    for record in anomalies:
        job = record.get("job") or {}
        snapshot = failure_snapshot(job, "anomaly_snapshot", str(record.get("firstSeenAt") or ""))
        if snapshot:
            uid = str(job["jobUuid"])
            facts.setdefault(uid, snapshot)
            _fill_identity(facts[uid], job)
            resolution = record.get("resolution") or {}
            if (resolution.get("originalJobUuid") == uid and resolution.get("successJobUuid")
                    and resolution.get("confirmedAt") and record.get("resolved")):
                facts[uid].setdefault("recovery", {key: resolution.get(key) for key in
                    ("originalJobUuid", "successJobUuid", "completedAt", "confirmedAt", "association")})
    for job in rows:
        snapshot = job.get("firstFailure") or failure_snapshot(job)
        uid = str(job.get("jobUuid") or "")
        if (uid and snapshot and str(snapshot.get("job", {}).get("jobUuid") or "") == uid
                and status_cn(snapshot["job"].get("status")) == "异常"):
            # Re-whitelist persisted inline evidence; never copy arbitrary payloads.
            safe = failure_snapshot(snapshot["job"], str(snapshot.get("source") or "run_records"), str(snapshot.get("observedAt") or ""))
            _fill_identity(safe, job)
            facts.setdefault(uid, safe)
            _fill_identity(facts[uid], safe["job"])
    return facts


def read_history():
    from . import storage
    path = storage.DATA_DIR / "execution_history.json"
    if not path.exists(): return {}
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if value.get("version") != 1 or not isinstance(value.get("failures"), dict):
        raise ValueError("历史失败证据格式异常，停止覆盖，请核对 execution_history.json")
    return value["failures"]


def persist_history(rows=(), anomalies=()):
    from .storage import anomaly_transaction, write_json
    with anomaly_transaction():
        before = read_history()
        facts = collect_history(rows, anomalies, before)
        if facts != before:
            write_json("execution_history.json", {"version": 1, "updatedAt": datetime.now().astimezone().isoformat(), "failures": facts})
        return facts
