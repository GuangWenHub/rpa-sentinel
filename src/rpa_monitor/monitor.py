from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path

from .codex_ai import CodexUnavailable, analyze, next_attempt_time
from .config import load_settings
from .retry import automatic_retry
from .recovery import reconcile_pending, merge_scan_anomalies
from .roster import workday
from .rules import annotate_attention, is_loop_task, normalize_job, task_name
from .storage import anomaly_transaction, housekeeping, read_json, read_ndjson, write_json, write_ndjson
from .yingdao import YingdaoClient, status_cn

TERMINAL_LABELS = {"完成", "异常", "已停止"}


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat()


def _within_window(now: datetime, settings: dict) -> bool:
    start = datetime.strptime(settings["start_time"], "%H:%M").time()
    end = datetime.strptime(settings["end_time"], "%H:%M").time()
    return start <= now.time().replace(tzinfo=None) <= end


def _scan_window(state: dict, now: datetime) -> tuple[datetime, datetime, bool]:
    """Legacy lastScanAt may come from a truncated scan and cannot be a checkpoint."""
    end = now.replace(microsecond=0)
    checkpoint = state.get("completedThrough")
    if not checkpoint:
        begin = (end - timedelta(days=1)).replace(hour=17, minute=30, second=0)
        return begin, end, True
    try:
        previous = datetime.fromisoformat(str(checkpoint).replace("Z", "+00:00"))
        previous = previous.astimezone(end.tzinfo) if previous.tzinfo else previous.replace(tzinfo=end.tzinfo)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("完整扫描时间点格式异常，请核对本地状态") from exc
    if previous > end:
        raise RuntimeError("完整扫描时间点晚于当前时间，请核对系统时钟")
    return previous - timedelta(minutes=5), end, False


def _merge(existing: list[dict], incoming: list[dict]) -> list[dict]:
    by_id = {str(x.get("jobUuid")): normalize_job(x) for x in existing if x.get("jobUuid")}
    for row in incoming:
        key = str(row.get("jobUuid", ""))
        if key:
            old = by_id.get(key, {})
            old.update(row)
            by_id[key] = normalize_job(old)
    return sorted(by_id.values(), key=lambda x: str(x.get("triggerTime", "")), reverse=True)


def _merge_detail(original: dict, detail: dict) -> dict:
    """Detail responses may omit the scheduled name and original trigger time."""
    result = dict(original)
    identity = {"taskName", "triggerTime", "robotName", "robotUuid", "robotClientUuid", "robotClientName"}
    result.update({key: value for key, value in detail.items()
                   if key != "executionTracking" and (key not in identity or value not in (None, ""))})
    result["statusCn"] = status_cn(result.get("status"))
    return normalize_job(result)


def _refresh_active_jobs(rows: list[dict], incoming: list[dict], client) -> tuple[list[dict], dict]:
    """Follow each known nonterminal execution across trigger-time scan windows."""
    fresh_ids = {str(job["jobUuid"]) for job in incoming if job.get("jobUuid")}
    observations = []
    stats = {"tracked": 0, "queried": 0, "queryFailed": 0, "fromList": 0, "terminal": 0, "remaining": 0}
    for job in rows:
        uid = str(job.get("jobUuid") or "")
        previous = job.get("executionTracking") or {}
        terminal = status_cn(job.get("status")) in TERMINAL_LABELS
        if not uid or (terminal and not previous.get("pending")):
            continue
        job["statusCn"] = status_cn(job.get("status"))
        stats["tracked"] += 1
        tracking = dict(previous)
        tracking["pending"] = True
        # A fresh list observation already confirms this execution's current state.
        if uid not in fresh_ids and status_cn(job.get("status")) not in TERMINAL_LABELS:
            stats["queried"] += 1
            tracking["lastAttemptAt"] = _iso_now()
            try:
                detail = client.query_job(uid)
                if not isinstance(detail, dict) or str(detail.get("jobUuid") or "") != uid or not detail.get("status"):
                    raise ValueError("Invalid tracked execution detail")
                job.update(_merge_detail(job, detail))
                observations.append(job)
            except Exception:
                tracking["state"] = "query_failed"
                job["executionTracking"] = tracking
                stats["queryFailed"] += 1
                stats["remaining"] += 1
                continue
        else:
            stats["fromList"] += 1
        terminal = status_cn(job.get("status")) in TERMINAL_LABELS
        tracking.update({"pending": not terminal, "state": "terminal" if terminal else "watching",
                         "lastCheckedAt": _iso_now()})
        job["executionTracking"] = tracking
        stats["terminal" if terminal else "remaining"] += 1
    return observations, stats


def _screenshot_url(detail: dict) -> str:
    for key in ("errorScreenshot", "screenshotUrl", "errorScreenshotUrl", "imageUrl"):
        if detail.get(key):
            return str(detail[key])
    for item in detail.get("screenshots", []) or []:
        if isinstance(item, str): return item
        if isinstance(item, dict) and (item.get("url") or item.get("downloadUrl")):
            return str(item.get("url") or item.get("downloadUrl"))
    return ""


def _upsert_anomalies(rows: list[dict], previous: list[dict]) -> list[dict]:
    by_id = {str(x.get("job", {}).get("jobUuid")): x for x in previous}
    now = _iso_now()
    for job in rows:
        if not job.get("executionIssue") and str(job.get("statusCn")) != "异常" and str(job.get("status", "")).lower() not in ("error", "failed", "fail", "timeout"):
            continue
        key = str(job.get("jobUuid"))
        if key not in by_id and _outside_anomaly_retention(job):
            continue
        record = by_id.get(key, {"firstSeenAt": now, "resolved": False})
        record.setdefault("job", deepcopy(job))
        keep_handled = record.get("needsAttention") and (record.get("resolved") or record.get("handlingStatus") in ("resolved", "ignored"))
        record.update({"lastSeenAt": now, "needsAttention": bool(job.get("needsAttention") or keep_handled), "isLoopTask": bool(job.get("isLoopTask"))})
        record.setdefault("handlingStatus", "resolved" if record.get("resolved") else "pending")
        if job.get("executionIssue") == "subtask_not_executed":
            record["aiState"] = "skipped_not_executed"
        elif job.get("isLoopTask"):
            record["aiState"] = "skipped_loop"
        elif not job.get("needsAttention"):
            record["aiState"] = "filtered"
        else:
            record.setdefault("aiState", "pending")
        by_id[key] = record
    return sorted(by_id.values(), key=lambda x: str(x.get("job", {}).get("triggerTime", "")), reverse=True)


def _outside_anomaly_retention(job: dict) -> bool:
    """Do not recreate expired anomalies from the longer-lived run cache."""
    try:
        now = datetime.now().astimezone()
        triggered = datetime.fromisoformat(str(job.get("triggerTime") or "").replace("Z", "+00:00"))
        triggered = triggered.astimezone(now.tzinfo) if triggered.tzinfo else triggered.replace(tzinfo=now.tzinfo)
        return triggered < now - timedelta(days=30)
    except (TypeError, ValueError):
        return False


def _analyze_pending(anomalies: list[dict], rows: list[dict], settings: dict) -> tuple[list[dict], list[dict]]:
    notices: list[dict] = []
    now = datetime.now().astimezone()
    for record in anomalies:
        job = record.get("job", {})
        if record.get("handlingStatus") in ("resolved", "ignored") or record.get("resolved") or not record.get("needsAttention") or is_loop_task(task_name(job)) or job.get("executionIssue") == "subtask_not_executed":
            continue
        state = record.get("aiState", "pending")
        retry_at = record.get("nextAiAttempt", "")
        if state == "done": continue
        if retry_at:
            try:
                if datetime.fromisoformat(retry_at) > now: continue
            except ValueError: pass
        try:
            result = analyze(job, str(job.get("screenshotPath", "")))
            record.update({"aiState": "done", "analysis": result, "nextAiAttempt": ""})
            if settings.get("ai_auto_retry", False):
                record["autoRetry"] = automatic_retry(job, settings, rows, result)
            notices.append({"type": "analysis", "jobUuid": job.get("jobUuid"), "title": task_name(job), "message": result.get("summary", "AI分析完成")})
        except CodexUnavailable as exc:
            record.update({"aiState": "failed_waiting", "aiError": str(exc), "nextAiAttempt": next_attempt_time()})
            notices.append({"type": "ai_failed", "jobUuid": job.get("jobUuid"), "title": task_name(job), "message": "AI分析失败，已转人工判断，30分钟后自动重试分析"})
        except Exception as exc:
            record.update({"aiState": "failed_waiting", "aiError": str(exc), "nextAiAttempt": next_attempt_time()})
            notices.append({"type": "ai_failed", "jobUuid": job.get("jobUuid"), "title": task_name(job), "message": "AI分析失败，已转人工判断"})
    return anomalies, notices


def run_scan(force: bool = False, analyze_ai: bool = True) -> dict:
    housekeeping()
    settings = load_settings()
    now = datetime.now().astimezone()
    if settings.get("paused") and not force:
        result = {"ok": True, "skipped": "paused", "message": "巡检已暂停", "updatedAt": _iso_now()}
        write_json("monitor_status.json", result); return result
    if not force and not _within_window(now, settings):
        result = {"ok": True, "skipped": "outside_window", "message": "当前不在巡检时间段", "updatedAt": _iso_now()}
        write_json("monitor_status.json", result); return result
    if settings.get("read_roster", True) and not force:
        on_duty, roster_state = workday(now.date())
        if on_duty is not True:
            result = {"ok": on_duty is False, "skipped": roster_state, "message": "当天未排班，已跳过" if on_duty is False else "排班读取失败，已停止本次巡检", "updatedAt": _iso_now()}
            write_json("monitor_status.json", result); return result

    state = read_json("monitor_state.json", {})
    begin, scan_end, first_full = _scan_window(state, now)
    client = YingdaoClient()
    try:
        incoming = client.list_jobs(begin.strftime("%Y-%m-%d %H:%M:%S"), scan_end.strftime("%Y-%m-%d %H:%M:%S"), full=True, size=100)
    except Exception:
        write_json("monitor_status.json", {"ok": False, "message": "执行记录分页读取失败，完整扫描时间点保持不变", "updatedAt": _iso_now()})
        raise
    rows = _merge(read_json("run_records.json", []), incoming)
    tracked_observations, tracking_stats = _refresh_active_jobs(rows, incoming, client)
    tracked_by_id = {str(job["jobUuid"]): job for job in tracked_observations}
    fresh = _merge(incoming, tracked_observations)
    rows = annotate_attention(rows, settings.get("loop_error_threshold", 5))

    with anomaly_transaction():
        snapshot = read_ndjson("anomalies.ndjson")
        queue_snapshot = read_json("recovery_queue.json", {})
        recycled_ids = {str(x.get("job", {}).get("jobUuid")) for x in read_ndjson("recycle_bin.ndjson")}
    known = {str(x.get("job", {}).get("jobUuid")) for x in snapshot}
    # Preserve an observed cancellation even if its detail already reflects a
    # later successful rerun. Recovery then resolves this exact child ID.
    issue_snapshots = [deepcopy(r) for r in rows if r.get("executionIssue") and str(r.get("jobUuid")) not in known
                       and str(r.get("jobUuid")) not in recycled_ids and not _outside_anomaly_retention(r)]
    for job in rows:
        is_issue = bool(job.get("executionIssue"))
        is_error = is_issue or str(job.get("statusCn")) == "异常" or str(job.get("status", "")).lower() in ("error", "failed", "fail", "timeout")
        if is_error and not _outside_anomaly_retention(job) and str(job.get("jobUuid")) not in known and str(job.get("jobUuid")) not in recycled_ids:
            try:
                detail = tracked_by_id.get(str(job.get("jobUuid")))
                if detail is None:
                    detail = client.query_job(str(job.get("jobUuid")))
                job.update(_merge_detail(job, detail))
                if is_issue:
                    fresh = _merge(fresh, [job])
                url = _screenshot_url(detail)
                if url:
                    try: job["screenshotPath"] = client.download_screenshot(url, str(job.get("jobUuid")))
                    except Exception as exc: job["screenshotError"] = str(exc)
            except Exception as exc:
                job["detailQueryError"] = str(exc)

    rows = annotate_attention(rows, settings.get("loop_error_threshold", 5))
    anomalies = _upsert_anomalies([r for r in rows if str(r.get("jobUuid")) not in recycled_ids] + issue_snapshots, deepcopy(snapshot))
    queue = deepcopy(queue_snapshot)
    observations, recovery_stats = reconcile_pending(anomalies, fresh, read_json("retry_chains.json", {}), client, queue, batch_size=settings.get("recovery_batch_size", 50))
    rows = annotate_attention(_merge(rows, observations), settings.get("loop_error_threshold", 5))
    write_json("run_records.json", rows)
    notices: list[dict] = [
        {"type": "new_error", "jobUuid": x.get("job", {}).get("jobUuid"), "title": task_name(x.get("job", {})), "message": "发现新的需关注异常"}
        for x in anomalies if x.get("needsAttention") and not x.get("resolved") and str(x.get("job", {}).get("jobUuid")) not in known
    ]
    with anomaly_transaction():
        anomalies = merge_scan_anomalies(anomalies, snapshot, read_ndjson("anomalies.ndjson"),
            {str(x.get("job", {}).get("jobUuid")) for x in read_ndjson("recycle_bin.ndjson")})
        write_ndjson("anomalies.ndjson", anomalies)
        if read_json("recovery_queue.json", {}) == queue_snapshot:
            write_json("recovery_queue.json", queue)
    page_count = getattr(client, "last_list_pages", 0)
    result = {"ok": True, "firstFull": first_full, "fetched": len(incoming), "records": len(rows), "anomalies": len(anomalies), "attention": sum(1 for x in anomalies if x.get("needsAttention") and not x.get("resolved")), "notifications": notices, "recoverySync": recovery_stats, "activeTracking": tracking_stats, "updatedAt": _iso_now(),
              "scanWindow": {"mode": "bootstrap" if first_full else "incremental", "begin": begin.isoformat(), "end": scan_end.isoformat(), "pages": page_count if isinstance(page_count, int) else 0}}
    write_json("monitor_status.json", result)
    # Advance only after every page and both record stores have been saved.
    with anomaly_transaction():
        state = read_json("monitor_state.json", {})
        checkpoint = state.get("completedThrough")
        if checkpoint:
            saved = datetime.fromisoformat(str(checkpoint).replace("Z", "+00:00"))
            saved = saved.astimezone(scan_end.tzinfo) if saved.tzinfo else saved.replace(tzinfo=scan_end.tzinfo)
        else:
            saved = None
        if saved is None or saved <= scan_end:
            state.update({"fullScanDate": now.date().isoformat(), "lastScanAt": _iso_now(), "lastCount": len(incoming), "completedThrough": scan_end.isoformat()})
            write_json("monitor_state.json", state)
    # Persist discovery independently of slow/interrupted AI work. Compare later
    # edits against this saved baseline so manual handling during AI wins.
    if analyze_ai:
        analysis_snapshot = deepcopy(anomalies)
        anomalies, ai_notices = _analyze_pending(anomalies, rows, settings)
        with anomaly_transaction():
            anomalies = merge_scan_anomalies(anomalies, analysis_snapshot, read_ndjson("anomalies.ndjson"),
                {str(x.get("job", {}).get("jobUuid")) for x in read_ndjson("recycle_bin.ndjson")})
            write_ndjson("anomalies.ndjson", anomalies)
        notices.extend(ai_notices)
        result.update({"anomalies": len(anomalies), "attention": sum(1 for x in anomalies if x.get("needsAttention") and not x.get("resolved")), "updatedAt": _iso_now()})
        write_json("monitor_status.json", result)
    return result


def sync_pending() -> dict:
    """Manually refresh all eligible anomalies without scanning, AI or retries."""
    settings = load_settings()
    with anomaly_transaction():
        snapshot = read_ndjson("anomalies.ndjson")
        queue_snapshot = read_json("recovery_queue.json", {})
        recycled = {str(r.get("job", {}).get("jobUuid")) for r in read_ndjson("recycle_bin.ndjson")}
    anomalies = deepcopy([r for r in snapshot if str(r.get("job", {}).get("jobUuid")) not in recycled])
    queue = deepcopy(queue_snapshot)
    observations, stats = reconcile_pending(anomalies, [], read_json("retry_chains.json", {}), YingdaoClient(), queue, full=True, source="manual_sync")
    with anomaly_transaction():
        current = read_ndjson("anomalies.ndjson")
        recycled = {str(r.get("job", {}).get("jobUuid")) for r in read_ndjson("recycle_bin.ndjson")}
        merged = merge_scan_anomalies(anomalies, snapshot, current, recycled)
        # Merge observations into the latest cache, not the pre-query snapshot.
        write_json("run_records.json", annotate_attention(_merge(read_json("run_records.json", []), observations), settings.get("loop_error_threshold", 5)))
        write_ndjson("anomalies.ndjson", merged)
        if read_json("recovery_queue.json", {}) == queue_snapshot:
            write_json("recovery_queue.json", queue)
    planned = {str(r.get("job", {}).get("jobUuid")): r.get("resolution", {}).get("confirmedAt")
               for r in anomalies if r.get("resolution") and r.get("resolved")}
    previously_pending = {str(r.get("job", {}).get("jobUuid")) for r in snapshot
                          if not r.get("resolved") and r.get("handlingStatus") in (None, "", "pending")}
    stats["resolved"] = sum(1 for r in merged if str(r.get("job", {}).get("jobUuid")) in previously_pending
                            and r.get("resolved") and r.get("resolution", {}).get("confirmedAt")
                            and r.get("resolution", {}).get("confirmedAt") == planned.get(str(r.get("job", {}).get("jobUuid"))))
    return {"ok": True, "recoverySync": stats, "updatedAt": _iso_now()}
