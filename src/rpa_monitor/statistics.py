"""Local execution statistics. Derived results never change operational evidence."""
from __future__ import annotations

import hashlib
import json
import secrets
from threading import RLock
import zlib
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

from .config import load_settings
from . import storage
from .rules import is_loop_task, task_name, normalize_job
from .storage import anomaly_transaction, read_json, read_ndjson, write_json
from .yingdao import status_cn
from .execution_history import collect_history, persist_history

STATISTICS_VERSION = 3

DEFAULTS = {"exclude_loops": False, "exclude_advanced": False, "retry_mode": "attempts", "stopped_as_failure": False}


def validate_rules(value):
    result = dict(DEFAULTS)
    for key in ("exclude_loops", "exclude_advanced", "stopped_as_failure"):
        if key in value:
            if not isinstance(value[key], bool): raise ValueError("统计开关必须为布尔值")
            result[key] = value[key]
    mode = value.get("retry_mode", "attempts")
    if mode not in ("attempts", "final"): raise ValueError("未知重试统计口径")
    result["retry_mode"] = mode
    return result


def load_rules():
    return validate_rules(read_json("statistics_rules.json", {}))


def save_rules(value):
    result = validate_rules(value)
    with anomaly_transaction(): write_json("statistics_rules.json", result)
    return result


def local_day(raw):
    try:
        value = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if value.tzinfo: value = value.astimezone(timezone(timedelta(hours=8)))
        return value.date().isoformat()
    except (ValueError, TypeError): return ""


def _summary(rows):
    counts = Counter(x["outcome"] for x in rows)
    denominator = counts["success"] + counts["failure"]
    return {"total": len(rows), "success": counts["success"], "failure": counts["failure"],
            "other": len(rows) - denominator, "denominator": denominator,
            "successRate": round(counts["success"] * 100 / denominator, 2) if denominator else None,
            "historicalFailure": sum(x.get("historicalFailure", 0) for x in rows),
            "recovered": sum(x.get("recovered", 0) for x in rows)}


def visual_statistics(daily, rpas, start, end):
    """Aggregate counts, never average percentages; empty buckets remain unknown."""
    trends = {}
    for granularity in ("day", "week", "month"):
        buckets = {}
        cursor = date.fromisoformat(start); last = date.fromisoformat(end)
        while cursor <= last:
            iso = cursor.isocalendar()
            key = cursor.isoformat() if granularity == "day" else f"{iso.year}-W{iso.week:02d}" if granularity == "week" else cursor.strftime("%Y-%m")
            bucket = buckets.setdefault(key, {"label": key, "start": cursor.isoformat(), "end": cursor.isoformat(), "total": 0, "success": 0, "failure": 0, "other": 0, "denominator": 0, "historicalFailure": 0, "recovered": 0})
            bucket["end"] = cursor.isoformat()
            sample = daily.get(cursor.isoformat(), {})
            for field in ("total", "success", "failure", "other", "denominator", "historicalFailure", "recovered"): bucket[field] += sample.get(field, 0)
            cursor += timedelta(days=1)
        for bucket in buckets.values():
            bucket["successRate"] = round(bucket["success"] * 100 / bucket["denominator"], 2) if bucket["denominator"] else None
        trends[granularity] = list(buckets.values())
    details = [{**item, "failureRate": round(item["failure"] * 100 / item["denominator"], 2) if item["denominator"] else None}
               for item in rpas if item["failure"] or item.get("historicalFailure")]
    failures = [item for item in details if item["failure"] and item["denominator"]]
    return {"trends": trends, "rankings": {
        "rate": sorted(failures, key=lambda x: (-x["failureRate"], -x["failure"], x["name"])),
        "count": sorted(failures, key=lambda x: (-x["failure"], -x["failureRate"], x["name"]))},
        "failureDetails": {
            "rate": sorted(details, key=lambda x: (-(x["failureRate"] or 0), -x["failure"], x["name"])),
            "count": sorted(details, key=lambda x: (-x["failure"], -(x["failureRate"] or 0), x["name"]))}}


def _identity(job):
    # An application is not a plan: two independent schedules must stay separate.
    if job.get("scheduleUuid"):
        return ("schedule", str(job["scheduleUuid"]), str(job.get("robotUuid") or task_name(job)))
    return ("name", task_name(job), str(job.get("robotUuid") or ""))


def _rpa_groups(jobs):
    grouped = defaultdict(list)
    for job in jobs.values(): grouped[_identity(job)].append(job)
    names = {}
    for key, group in grouped.items():
        ordered = sorted(group, key=lambda job: str(job.get("triggerTime") or job.get("startTime") or ""))
        names[key] = task_name(ordered[-1])
    counts = Counter(names.values())
    return {key: {"name": name if counts[name] == 1 else f'{name} · {"计划" if key[0] == "schedule" else "应用"} {key[1] if key[0] == "schedule" else key[2]}',
                  "aliases": sorted({task_name(job) for job in grouped[key]}),
                  "identityBasis": key[0], "scheduleUuid": key[1] if key[0] == "schedule" else ""}
            for key, name in names.items()}


def calculate(rows, chains, rules, start, end, rpa="", failure_history=None, *, loop_task_names=(), samples=None):
    start = date.fromisoformat(start).isoformat(); end = date.fromisoformat(end).isoformat()
    if start > end: raise ValueError("开始日期不能晚于结束日期")
    rules = validate_rules(rules)
    selected_rpas = {rpa} if isinstance(rpa, str) and rpa else set(rpa or [])
    jobs = {str(x["jobUuid"]): x for x in rows if x.get("jobUuid")}
    facts = collect_history(rows, existing=failure_history)
    for uid, fact in facts.items():
        jobs.setdefault(uid, dict(fact["job"]))
    # Preserve original failure identity/date when detail has overwritten them.
    origins = {uid: {**job, **{k: v for k, v in facts.get(uid, {}).get("job", {}).items()
                              if k in ("taskName", "triggerTime", "robotName", "robotUuid", "scheduleUuid")}}
               for uid, job in jobs.items()}
    identity_rows = {**origins, **{uid + ":current": job for uid, job in jobs.items()
                                  if _identity(job) == _identity(origins[uid])}}
    identities = _rpa_groups(identity_rows)
    # Only explicit retry edges are evidence; unrelated same-name jobs never merge.
    parent_options = defaultdict(set)
    for chain in chains.values():
        for entry in chain.get("history", []):
            child, parent = entry.get("new_job_uuid"), entry.get("job_uuid")
            if child and parent and child != parent: parent_options[str(child)].add(str(parent))
    parents = {child: next(iter(values)) for child, values in parent_options.items() if len(values) == 1}
    ambiguous = {child for child, values in parent_options.items() if len(values) != 1}

    def root_for(key):
        seen = set()
        while key in parents and key not in seen:
            seen.add(key); key = parents[key]
        return key

    groups = defaultdict(list)
    for key, job in jobs.items(): groups[root_for(key) if rules["retry_mode"] == "final" else key].append(job)
    items = []; excluded = 0; excluded_advanced = 0; invalid = 0; incomplete = 0
    for root, group in groups.items():
        if root not in jobs:
            incomplete += len(group)
            continue
        origin = origins[root]; identity = _identity(origin); group_info = identities[identity]; name = group_info["name"]
        day = local_day(origin.get("triggerTime") or origin.get("startTime"))
        if not day: invalid += 1; continue
        if not start <= day <= end or (selected_rpas and not selected_rpas.intersection({name, *group_info["aliases"]})): continue
        if rules["exclude_advanced"] and normalize_job(dict(origin))["isAdvancedTask"]:
            excluded_advanced += 1; continue
        if rules["exclude_loops"] and is_loop_task(name, loop_task_names): excluded += 1; continue
        latest = jobs[root]
        # Follow explicit child edges for final outcome and recovery evidence.
        # A cycle, conflicting parents or a branch is not a confirmed final state.
        seen = set(); key = root
        while True:
            if key in seen or key in ambiguous: latest = {}; break
            seen.add(key)
            children = [child for child, parent in parents.items() if parent == key]
            if not children: break
            if len(children) != 1: latest = {}; break
            key = children[0]; latest = jobs.get(key, {})
        state = status_cn(latest.get("status"))
        failed_ids = [str(job["jobUuid"]) for job in group if str(job["jobUuid"]) in facts]
        historical = len(failed_ids)
        recovered = historical if state == "完成" else 0
        if rules["retry_mode"] == "attempts":
            # One ID with confirmed failure stays failed even when that ID later
            # succeeds. Recovery is additional information, never a new attempt.
            sample_state = "异常" if root in facts else status_cn(jobs[root].get("status"))
        else: sample_state = state
        outcome = "success" if sample_state == "完成" else "failure" if sample_state == "异常" or (sample_state == "已停止" and rules["stopped_as_failure"]) else "other"
        if samples is not None:
            from .web_records import _display, _millis
            begin, finish = _millis(latest.get("startTime")), _millis(latest.get("endTime"))
            samples.append({"id": str(root), "name": name, "day": day, "state": sample_state, "final": state,
                            "time": _millis(origin.get("triggerTime") or origin.get("startTime")),
                            "robot": _display(latest.get("robotClientName") or origin.get("robotClientName"), 100),
                            "duration": (finish - begin) // 1000 if begin and finish and finish >= begin else None,
                            "outcome": outcome, "recovered": recovered, "historicalFailure": historical})
        items.append({"day": day, "name": name, "identity": identity, "outcome": outcome,
                      "historicalFailure": historical, "recovered": recovered})
    daily = defaultdict(list); names = defaultdict(list)
    for item in items: daily[item["day"]].append(item); names[item["name"]].append(item)
    coverage = sorted(filter(None, (local_day(x.get("triggerTime") or x.get("startTime")) for x in jobs.values())))
    result = {"summary": _summary(items), "daily": {day: _summary(values) for day, values in sorted(daily.items())},
            "rpas": [{**identities[values[0]["identity"]], **_summary(values)} for name, values in sorted(names.items())],
            "availableRpas": sorted({info["name"] for info in identities.values()}), "rules": rules,
            "excludedLoops": excluded, "excludedAdvanced": excluded_advanced, "invalidDates": invalid, "incompleteChainRecords": incomplete,
            "coverageStart": coverage[0] if coverage else "", "coverageEnd": coverage[-1] if coverage else "",
            "start": start, "end": end, "rpa": rpa, "selectedRpas": sorted(selected_rpas), "statisticsVersion": STATISTICS_VERSION,
            "groupingNote": "有计划ID时按计划与应用分组并显示曾用名；缺少计划ID时保留名称与应用区别，不将应用ID相同的不同计划合并。",
            "historyNote": "历史失败按已证实失败的执行ID去重；同ID多次尝试次数无法恢复，不推算失败尝试数。人工已解决不等于恢复成功。"}
    result.update(visual_statistics(result["daily"], result["rpas"], start, end))
    return result


# Drill-down must use exactly the same identity grouping and retry chain as the chart.
# Keep two compressed, projected reports for open tabs. Never persist raw job payloads.
_reports = {}
_reports_lock = RLock()


def forget_samples():
    with _reports_lock:
        _reports.clear()


def details(body):
    key = body.get("detailId")
    start, end = body.get("start"), body.get("end")
    offset, outcome, task = body.get("offset", 0), body.get("outcome", ""), body.get("name", "")
    if (not all(isinstance(x, str) for x in (key, start, end, task))
            or type(offset) is not int or offset < 0 or outcome not in ("", "failure", "recovered", "success", "other")):
        raise ValueError("统计明细查询参数无效")
    with _reports_lock:
        packed = _reports.get((storage.DATA_DIR, key))
    if not packed:
        raise ValueError("明细已过期，请刷新统计图表")
    selected = []
    for item in json.loads(zlib.decompress(packed)):
        if not start <= item["day"] <= end or (task and item["name"] != task):
            continue
        if outcome == "recovered":
            if not item["recovered"]:
                continue
        elif outcome and item["outcome"] != outcome:
            continue
        selected.append(item)
    return {"total": len(selected), "rows": selected[offset:offset + 50]}


def report(start, end, rpa="", *, with_samples=False):
    with anomaly_transaction():
        rows = read_json("run_records.json", []); chains = read_json("retry_chains.json", {}); rules = load_rules()
        facts = persist_history(rows, [*read_ndjson("anomalies.ndjson"), *read_ndjson("recycle_bin.ndjson")])
        status_sync = read_json("terminal_recheck.json", {}).get("summary", {})
    loop_task_names = sorted(load_settings()["loop_task_names"]) if rules["exclude_loops"] else []
    samples = [] if with_samples else None
    result = calculate(rows, chains, rules, start, end, rpa, facts, loop_task_names=loop_task_names, samples=samples)
    result["statusSync"] = status_sync
    today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    if start <= today <= end:
        current = result["daily"].get(today, _summary([]))
    else:
        current = calculate(rows, chains, rules, today, today, rpa, facts, loop_task_names=loop_task_names,
                            samples=samples)["summary"]
    result["today"] = {"date": today, **current}
    if with_samples:
        samples.sort(key=lambda r: r["time"] or 0, reverse=True)
        key = secrets.token_urlsafe(18)
        packed = zlib.compress(json.dumps(samples, ensure_ascii=False, separators=(",", ":")).encode(), 1)
        with _reports_lock:
            _reports[(storage.DATA_DIR, key)] = packed
            while len(_reports) > 2:
                del _reports[next(iter(_reports))]
        # Web cache uses the local SQLite projection, not another full JSON history.
        return {**result, "detailId": key}
    with anomaly_transaction():
        cache = read_json("statistics_cache.json", {})
        key = hashlib.sha256(json.dumps([STATISTICS_VERSION, start, end, rpa, result["rules"], loop_task_names], sort_keys=True).encode()).hexdigest()
        cache[key] = {"generatedAt": datetime.now().astimezone().isoformat(), "result": result}
        # Preserve legacy snapshots for before/after audit; bound only current queries.
        legacy = {k: v for k, v in cache.items() if v.get("result", {}).get("statisticsVersion") != STATISTICS_VERSION}
        current = {k: v for k, v in cache.items() if v.get("result", {}).get("statisticsVersion") == STATISTICS_VERSION}
        cache = {**legacy, **dict(list(current.items())[-100:])}
        write_json("statistics_cache.json", cache)
    return result


def clear_cache(expected=None):
    with anomaly_transaction(), _reports_lock:
        cache = read_json("statistics_cache.json", {})
        active = [key for folder, key in _reports if folder == storage.DATA_DIR]
        version = hashlib.sha256(json.dumps([cache, active], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if expected is None: return {"count": len(cache) + len(active), "version": version}
        if expected != version: raise ValueError("统计缓存在确认期间发生变化，请重新预览")
        if cache:
            write_json("statistics_cache.json", {})
        for key in active:
            _reports.pop((storage.DATA_DIR, key), None)
        return {"cleared": len(cache) + len(active)}
