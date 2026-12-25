from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from functools import wraps
from time import monotonic

from .screenshots import analysis_image, screenshot_path, stored_reference
from .codex_ai import analyze, next_attempt_time
from .ai_backend import AIUnavailable
from .config import load_settings
from .retry import automatic_retry
from .recovery import reconcile_pending, reconcile_console_retries, merge_scan_anomalies, is_pending
from .console_recovery import ConsoleRetryLookup
from .roster import workday
from .rules import annotate_attention, is_loop_task, normalize_job, task_name
from .storage import anomaly_transaction, operation_lock, housekeeping, read_json, read_ndjson, record_diagnostic, write_json, write_ndjson
from .yingdao import OpenAPIError, SCREENSHOT_FIELDS, YingdaoClient, status_cn, without_image_links
from .execution_history import retain_failure
from .failure_timeline import _failure_text, preserve, capture_image
from .terminal_sync import sync_terminal_states
from .web_connection import PatrolClient, patrol_client

TERMINAL_LABELS = {"完成", "异常", "已停止"}


def serialized_execution_sync(function):
    """A scan and a standalone status batch must not save stale full caches."""
    @wraps(function)
    def run(*args, **kwargs):
        with operation_lock("execution_sync") as acquired:
            if not acquired: return {"ok": True, "skipped": "execution_sync_busy", "updatedAt": _iso_now()}
            return function(*args, **kwargs)
    return run


def _board_terminal_sync(client, **kwargs):
    try:
        return sync_terminal_states(client, **kwargs)
    except OSError as exc:
        return {"ok": False, "diagnosticId": record_diagnostic("terminal-sync:board", exc)}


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


def _merge(existing: list[dict], incoming: list[dict], *, details: bool = False) -> list[dict]:
    by_id = {str(x.get("jobUuid")): normalize_job(without_image_links(dict(x))) for x in existing if x.get("jobUuid")}
    for row in incoming:
        key = str(row.get("jobUuid", ""))
        if key:
            old = by_id.get(key, {})
            if details:
                by_id[key] = _merge_detail(old, row)
                continue
            evidence = retain_failure(old, row)
            old = preserve(old, row, {**old, **row})
            if evidence: old["firstFailure"] = evidence
            by_id[key] = normalize_job(without_image_links(old))
    return sorted(by_id.values(), key=lambda x: str(x.get("triggerTime", "")), reverse=True)


def _merge_detail(original: dict, detail: dict) -> dict:
    """Detail responses may omit the scheduled name and original trigger time."""
    result = dict(original)
    evidence = retain_failure(original, detail)
    identity = {"taskName", "triggerTime", "robotName", "robotUuid", "scheduleUuid", "robotClientUuid", "robotClientName"}
    result.update({key: value for key, value in detail.items()
                   if key != "executionTracking" and (key not in identity or value not in (None, ""))})
    without_image_links(result)
    result["statusCn"] = status_cn(result.get("status"))
    if evidence: result["firstFailure"] = evidence
    return normalize_job(preserve(original, detail, result))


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
                # Keep the raw detail for screenshot attribution. The merged
                # row can still contain a previous attempt's URL.
                observations.append(detail)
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
    for key in SCREENSHOT_FIELDS[:-1]:
        if detail.get(key):
            return str(detail[key])
    items = detail.get("screenshots")
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str): return item
        if isinstance(item, dict) and (item.get("url") or item.get("downloadUrl")):
            return str(item.get("url") or item.get("downloadUrl"))
    return ""


def _capture_retries(client, rows, details, active_ids):
    # Only the raw response can supply a screenshot for this attempt. A merged
    # job may still contain the first failure's signed URL.
    targets = {str(job.get("jobUuid")): job for job in details
               if str(job.get("jobUuid")) in active_ids and _screenshot_url(job)}
    if targets:
        for row in rows:
            detail = targets.get(str(row.get("jobUuid")))
            if detail and len(row.get("failureEvents", [])) > 1:
                capture_image(client, row, detail, _screenshot_url(detail))


def _failure_window(job):
    try:
        start, end = (int(datetime.fromisoformat(job[key].replace("Z", "+00:00")).timestamp() * 1000)
                      for key in ("startTime", "endTime"))
        if 0 < start <= end:
            return start, end
    except (KeyError, AttributeError, ValueError, OSError, OverflowError, TypeError):
        pass
    return None


def _same_failure(reference, detail):
    if not isinstance(detail, dict) or status_cn(detail.get("status")) != "异常" or detail.get("executionIssue"):
        return False
    window = _failure_window(reference)
    return bool(window and window == _failure_window(detail) and reference.get("jobUuid") == detail.get("jobUuid")
                and all(not reference.get(k) or reference[k] == detail.get(k) for k in ("robotUuid", "robotClientUuid")))


def _retain_summary(job, window, summary):
    """Only fill an empty field for this attempt, including its frozen event."""
    if not window or not summary or summary == "…" or job.get("executionIssue"):
        return
    if status_cn(job.get("status")) == "异常" and _failure_window(job) == window and not _failure_text(job):
        job["remark"] = summary
    for event in job.get("failureEvents") or []:
        if ((event.get("start"), event.get("end")) == window and not event.get("issue")
                and not event.get("summary")):
            event["summary"] = summary


def _supplement_evidence(client, anomalies, rows, details, *, known=None, manual=False):
    """Keep verified text and image independently. Neither changes the handling decision."""
    plugin = getattr(client, "source", None) == "plugin"
    fresh = {}
    for detail in details:
        uid = detail.get("jobUuid")
        if not uid:
            continue
        previous = fresh.get(uid)
        # Some lists include the image even if the matching detail omits it.
        if previous and _same_failure(previous, detail):
            if _screenshot_url(previous) and not _screenshot_url(detail):
                detail = {**detail, "screenshotUrl": _screenshot_url(previous)}
            if _failure_text(previous) and not _failure_text(detail):
                detail = {**detail, "remark": _failure_text(previous)}
        fresh[uid] = detail
    if not fresh:
        return
    jobs = {r["jobUuid"]: r for r in rows if r.get("jobUuid") in fresh}
    now = int(datetime.now().timestamp())
    api = None
    remaining = 10
    deadline = monotonic() + 20
    known = known if known is not None else set(fresh)
    candidates = [r for r in anomalies if r.get("job", {}).get("jobUuid") in jobs]

    def priority(record):
        # Rotate the budget even when the first page never has any screenshots.
        return (record["job"]["jobUuid"] in known, record.get("screenshotCheck", {}).get("at", 0))

    for record in sorted(candidates, key=priority):
        original = record["job"]
        uid = original["jobUuid"]
        row, observed = jobs.get(uid), fresh.get(uid)
        if (not row or original.get("executionIssue")
                or status_cn(observed.get("status")) != "异常" or observed.get("executionIssue")):
            continue
        window = _failure_window(observed)
        events = row.get("failureEvents") or []
        retry = len(events) > 1
        event = events[-1] if events else {}
        if event and (retry or window) and (event.get("start"), event.get("end")) != window:
            continue
        if not retry and not _same_failure(original, observed):
            # A fresh API detail can omit the start time or app identity. Only
            # the first discovery can use its own image without a second lookup.
            if (plugin or uid in known or not _screenshot_url(observed)
                    or any(observed.get(k) and original.get(k) and observed[k] != original[k]
                           for k in ("startTime", "endTime", "robotUuid", "robotClientUuid"))):
                continue
        has_image = bool(event.get("image") if retry else screenshot_path(original))
        summary = _failure_text(observed) or _failure_text({"remark": event.get("summary"), "jobUuid": uid})
        if not retry:
            summary = summary or _failure_text(original)
        if summary and window:
            _retain_summary(row, window, summary)
            if not retry:
                _retain_summary(original, window, summary)
        if (has_image and summary) or not is_pending(record, include_unfocused=True):
            continue
        detail, downloader = observed, client
        if plugin:
            if getattr(client, "mode", None) != "fallback":
                continue
            if not remaining or monotonic() >= deadline:
                continue
            if not window or not (observed.get("robotUuid") or observed.get("robotClientUuid")):
                continue
            previous = record.get("screenshotCheck") or {}
            if (not manual and previous.get("window") == list(window)
                    and 0 <= now - previous.get("at", 0) < 1800):
                continue
            remaining -= 1
            check = record["screenshotCheck"] = {"at": now, "window": list(window)}
            try:
                if api is None:
                    api = client.api_factory()
                detail, downloader = api.query_job(uid), api
            except Exception as exc:
                check["error"] = type(exc).__name__
                if api is None or (isinstance(exc, OpenAPIError) and (exc.auth or exc.limited or exc.expired)):
                    remaining = 0
                continue
            if (not _same_failure(observed, detail)
                    or (not retry and not _same_failure(original, detail))):
                check["error"] = "identity_mismatch"
                continue
            # Capture the message before any image I/O. A missing or expired
            # image must not discard the verified error returned alongside it.
            if not summary:
                summary = _failure_text(detail)
                if summary:
                    _retain_summary(row, window, summary)
                    if not retry:
                        _retain_summary(original, window, summary)
                    if has_image:
                        record.pop("screenshotCheck", None)
        if has_image:
            continue
        url = _screenshot_url(detail)
        if not url:
            continue
        if retry:
            _capture_retries(downloader, [row], [detail], {uid})
            continue
        try:
            path = downloader.download_screenshot(url, uid)
        except Exception as exc:
            original["screenshotError"] = type(exc).__name__
            continue
        if path:
            original["screenshotPath"] = row["screenshotPath"] = stored_reference(path, uid)
            original.pop("screenshotError", None)
            if summary:
                record.pop("screenshotCheck", None)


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
        elif record.get("aiState") == "skipped_loop":
            record["aiState"] = "done" if record.get("analysis") else "pending"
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


def _still_pending(snapshot: dict) -> bool:
    # A user may have handled this failure while analysis was running.
    uid = snapshot["job"].get("jobUuid")
    if not uid:
        return False
    with anomaly_transaction():
        if any(r.get("job", {}).get("jobUuid") == uid for r in read_ndjson("recycle_bin.ndjson")):
            return False
        matches = [r for r in read_ndjson("anomalies.ndjson") if r.get("job", {}).get("jobUuid") == uid]
        return matches == [snapshot]


def _analyze_pending(anomalies: list[dict], rows: list[dict], settings: dict) -> tuple[list[dict], list[dict]]:
    notices: list[dict] = []
    now = datetime.now().astimezone()
    loop_task_names = settings.get("loop_task_names", ())
    for record in anomalies:
        job = record.get("job", {})
        if record.get("handlingStatus") in ("resolved", "ignored") or record.get("resolved") or not record.get("needsAttention") or is_loop_task(task_name(job), loop_task_names) or job.get("executionIssue") == "subtask_not_executed":
            continue
        state = record.get("aiState", "pending")
        retry_at = record.get("nextAiAttempt", "")
        if state == "done": continue
        if retry_at:
            try:
                if datetime.fromisoformat(retry_at) > now: continue
            except ValueError: pass
        retry_started = False
        try:
            before_analysis = deepcopy(record)
            result = analyze(job, analysis_image(job))
            record.update({"aiState": "done", "analysis": result, "nextAiAttempt": ""})
            from .web_actions import reserved_for_manual
            if settings.get("ai_auto_retry", False) and not reserved_for_manual(job) and _still_pending(before_analysis):
                retry_started = True
                record["autoRetry"] = automatic_retry(job, settings, rows, result)
            notices.append({"type": "analysis", "jobUuid": job.get("jobUuid"), "title": task_name(job), "message": result.get("summary", "AI分析完成")})
        except AIUnavailable as exc:
            record.update({"aiState": "failed_waiting", "aiError": str(exc), "nextAiAttempt": next_attempt_time()})
            notices.append({"type": "ai_failed", "jobUuid": job.get("jobUuid"), "title": task_name(job), "message": "AI分析失败，已转人工判断，30分钟后自动重试分析"})
        except Exception as exc:
            notice = {"type": "ai_failed", "jobUuid": job.get("jobUuid"), "title": task_name(job),
                      "message": "AI分析失败，已转人工判断"}
            if retry_started:
                # Only a definite refusal proves submission failed. A timeout or
                # a local save error may follow acceptance by the platform.
                rejected = isinstance(exc, OpenAPIError) and (
                    exc.auth or exc.expired or exc.limited or
                    (exc.code and not exc.transient and not 500 <= int(exc.code) <= 599))
                outcome = "failed" if rejected else "unknown"
                # The analysis succeeded. Never turn an ambiguous submission
                # into a new automatic attempt when the AI backoff expires.
                record.update(aiState="done", aiError="", nextAiAttempt="",
                              autoRetry={"submission": outcome})
                notice.update(retryState=outcome,
                              message="AI 自动重试提交失败" if rejected else "AI 自动重试状态待核实")
            else:
                record.update(aiState="failed_waiting", aiError=str(exc), nextAiAttempt=next_attempt_time())
            notices.append(notice)
    return anomalies, notices


@serialized_execution_sync
def run_scan(force: bool = False, analyze_ai: bool = True, *, link=None) -> dict:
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
    with patrol_client(settings, YingdaoClient, link) as client:
        return _scan_with_client(client, now, settings, analyze_ai, begin, scan_end, first_full)


def _scan_with_client(client, now, settings, analyze_ai, begin, scan_end, first_full):
    try:
        incoming = client.list_jobs(begin.strftime("%Y-%m-%d %H:%M:%S"), scan_end.strftime("%Y-%m-%d %H:%M:%S"), full=True, size=100)
    except Exception:
        write_json("monitor_status.json", {"ok": False, "message": "执行记录分页读取失败，完整扫描时间点保持不变", "updatedAt": _iso_now()})
        raise
    rows = _merge(read_json("run_records.json", []), incoming)
    if isinstance(client, PatrolClient):
        client.remember(rows)
    tracked_observations, tracking_stats = _refresh_active_jobs(rows, incoming, client)
    tracked_by_id = {str(job["jobUuid"]): job for job in tracked_observations}
    fresh = _merge(incoming, tracked_observations)
    rows = annotate_attention(rows, settings.get("loop_error_threshold", 5), settings.get("loop_task_names", ()))

    with anomaly_transaction():
        snapshot = read_ndjson("anomalies.ndjson")
        queue_snapshot = read_json("recovery_queue.json", {})
        recycled_ids = {str(x.get("job", {}).get("jobUuid")) for x in read_ndjson("recycle_bin.ndjson")}
    known = {str(x.get("job", {}).get("jobUuid")) for x in snapshot}
    # Preserve an observed cancellation even if its detail already reflects a
    # later successful rerun. Recovery then resolves this exact child ID.
    issue_snapshots = [deepcopy(r) for r in rows if r.get("executionIssue") and str(r.get("jobUuid")) not in known
                       and str(r.get("jobUuid")) not in recycled_ids and not _outside_anomaly_retention(r)]
    queried_details = set()
    discovered_details = []
    for job in rows:
        is_issue = bool(job.get("executionIssue"))
        is_error = is_issue or str(job.get("statusCn")) == "异常" or str(job.get("status", "")).lower() in ("error", "failed", "fail", "timeout")
        if is_error and not _outside_anomaly_retention(job) and str(job.get("jobUuid")) not in known and str(job.get("jobUuid")) not in recycled_ids:
            try:
                detail = tracked_by_id.get(str(job.get("jobUuid")))
                if detail is None:
                    queried_details.add(str(job.get("jobUuid")))
                    detail = client.query_job(str(job.get("jobUuid")))
                    if detail.get("jobUuid") != job.get("jobUuid"):
                        raise ValueError("执行身份不匹配")
                    job.update(_merge_detail(job, detail))
                if is_issue:
                    fresh = _merge(fresh, [job])
                discovered_details.append(detail)
            except Exception as exc:
                job["detailQueryError"] = str(exc)

    rows = annotate_attention(rows, settings.get("loop_error_threshold", 5), settings.get("loop_task_names", ()))
    anomalies = _upsert_anomalies([r for r in rows if str(r.get("jobUuid")) not in recycled_ids] + issue_snapshots, deepcopy(snapshot))
    queue = deepcopy(queue_snapshot)
    observations, recovery_stats = reconcile_pending(anomalies, fresh, read_json("retry_chains.json", {}), client, queue, batch_size=settings.get("recovery_batch_size", 50))
    rows = annotate_attention(_merge(rows, observations, details=True), settings.get("loop_error_threshold", 5), settings.get("loop_task_names", ()))
    _supplement_evidence(client, anomalies, rows,
                       [*incoming, *tracked_observations, *discovered_details, *observations], known=known)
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
    result = {"ok": True, "connectionSource": client.last_read if isinstance(client, PatrolClient) else "key",
              "firstFull": first_full, "fetched": len(incoming), "records": len(rows), "anomalies": len(anomalies), "attention": sum(1 for x in anomalies if x.get("needsAttention") and not x.get("resolved")), "notifications": notices, "recoverySync": recovery_stats, "activeTracking": tracking_stats, "updatedAt": _iso_now(),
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
    # Handled/stopped failures have a separate bounded current-state refresh;
    # they must not disappear simply because the anomaly handling queue is done.
    result["terminalSync"] = _board_terminal_sync(client, now=now,
        skip_ids={str(job.get("jobUuid")) for job in [*incoming, *tracked_observations, *observations]} | queried_details
                 | {str(record.get("job", {}).get("jobUuid")) for record in anomalies if is_pending(record)})
    if isinstance(client, PatrolClient):
        result["connectionSource"] = client.last_read
        client.close()
    write_json("monitor_status.json", result)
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


def sync_pending(console=None, *, link=None) -> dict:
    """Manually refresh all eligible anomalies without scanning, AI or retries."""
    with operation_lock("execution_sync", wait_seconds=180) as acquired:
        if not acquired:
            return {"ok": True, "skipped": "execution_sync_busy", "updatedAt": _iso_now()}
        return _sync_pending(console, link)


def _sync_pending(console, link=None) -> dict:
    settings = load_settings()
    with patrol_client(settings, YingdaoClient, link) as client:
        return _sync_with_client(client, settings, console if settings.get("yingdao_connection") != "key" else None)


def _sync_with_client(client, settings, console) -> dict:
    with anomaly_transaction():
        snapshot = read_ndjson("anomalies.ndjson")
        queue_snapshot = read_json("recovery_queue.json", {})
        recycled = {str(r.get("job", {}).get("jobUuid")) for r in read_ndjson("recycle_bin.ndjson")}
        cached_jobs = read_json("run_records.json", []) if console or (isinstance(client, PatrolClient) and client.source == "plugin") else []
    anomalies = deepcopy([r for r in snapshot if str(r.get("job", {}).get("jobUuid")) not in recycled])
    queue = deepcopy(queue_snapshot)
    if isinstance(client, PatrolClient):
        client.remember(cached_jobs)
    chains = read_json("retry_chains.json", {})
    observations, stats = reconcile_pending(anomalies, [], chains, client, queue, full=True, source="manual_sync")
    console_stats = {"state": "not_connected"}
    if console:
        extra, console_stats = reconcile_console_retries(anomalies, chains, ConsoleRetryLookup(console, cached_jobs), client)
        # Detail often omits schedule and trigger time. Do not add a detached
        # execution to the statistics cache when it has not been discovered.
        known = {row.get("jobUuid") for row in cached_jobs}
        observations.extend(job for job in extra if job["jobUuid"] in known)
    # Keep network operations outside the anomaly lock.
    failures = [job for job in observations if status_cn(job.get("status")) == "异常"]
    if failures:
        if not cached_jobs:
            cached_jobs = read_json("run_records.json", [])
        raw_ids = {job["jobUuid"] for job in failures}
        merged_images = _merge([r for r in cached_jobs if r.get("jobUuid") in raw_ids], failures, details=True)
        _supplement_evidence(client, anomalies, merged_images, failures, manual=True)
        enriched = {row["jobUuid"]: row for row in merged_images}
        for job in failures:
            row = enriched[job["jobUuid"]]
            if _same_failure(job, row):
                _retain_summary(job, _failure_window(job), _failure_text(row))
            for field in ("failureEvents", "screenshotPath"):
                if row.get(field):
                    job[field] = row[field]
    with anomaly_transaction():
        current = read_ndjson("anomalies.ndjson")
        recycled = {str(r.get("job", {}).get("jobUuid")) for r in read_ndjson("recycle_bin.ndjson")}
        merged = merge_scan_anomalies(anomalies, snapshot, current, recycled)
        # Merge observations into the latest cache, not the pre-query snapshot.
        current_rows = read_json("run_records.json", [])
        rows = annotate_attention(_merge(current_rows, observations, details=True), settings.get("loop_error_threshold", 5), settings.get("loop_task_names", ()))
        if rows != current_rows:
            write_json("run_records.json", rows)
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
    if console:
        console_stats["resolved"] = sum(
            1 for row in merged if (uid := str(row.get("job", {}).get("jobUuid"))) in previously_pending
            and row.get("resolved") and row.get("resolution", {}).get("association") == "console_retry"
            and row["resolution"].get("confirmedAt") == planned.get(uid))
    terminal = _board_terminal_sync(client, skip_ids={str(job.get("jobUuid")) for job in observations}
        | {str(record.get("job", {}).get("jobUuid")) for record in snapshot if is_pending(record, include_unfocused=True)})
    return {"ok": True, "recoverySync": stats, "consoleRetrySync": console_stats,
            "connectionSource": client.last_read if isinstance(client, PatrolClient) else "key",
            "terminalSync": terminal, "updatedAt": _iso_now()}
