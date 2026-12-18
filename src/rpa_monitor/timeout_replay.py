"""Read-only, calendar-split validation from the locally retained console evidence."""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import timedelta
import json
import sqlite3

from .config import DATA_DIR
from .storage import read_json
from .timeout_cache import DATABASE, read_review, scope
from .timeout_suggestions import (
    OBSERVATIONS, SECRET, Sample, _has_retry, _local_retry_ids, _status_exclusion,
    formula, moment, verified_samples,
)


DAY = timedelta(days=1)
VERSIONS = {"console-history-v1", "console-history-v2"}
REPLAY_REVIEW = "plan_timeout_replay.json"


def application_cache_summary():
    """Report the newest contiguous run of application lists, without asserting task coverage."""
    path = DATA_DIR / DATABASE
    if not path.is_file():
        return ""
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.execute("BEGIN")
            windows = []
            for key, in db.execute("SELECT key FROM evidence WHERE scope=? AND kind='job_list'", (scope(),)):
                version, low, high = json.loads(key)
                low, high = moment(low), moment(high)
                if version == "jobs-v1" and low and high and high > low:
                    windows.append((high, low, key))
            if not windows:
                return ""
            start = end = max(windows)[0]
            jobs = set()
            for high, low, key in sorted(windows, reverse=True):
                if high != start:
                    continue
                payload, = db.execute("SELECT payload FROM evidence WHERE scope=? AND kind='job_list' AND key=?",
                                      (scope(), key)).fetchone()
                jobs.update(json.loads(payload).keys())
                start = low
        return (f"仅应用运行列表 · {start:%Y-%m-%d %H:%M} 至 {end:%Y-%m-%d %H:%M} · "
                f"去重后 {len(jobs):,} 条。计划归属仍以控制台记录为准。")
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
        return "无法核对应用列表缓存，请重新读取。"


def saved_replay_review():
    """Display the separately authorized historical review, never populate live fields."""
    value = read_json(REPLAY_REVIEW, {}, initialize=False)
    if not isinstance(value, dict) or value.get("version") != 1 or value.get("scope") != scope():
        return ""
    start, end = moment(value.get("start")), moment(value.get("end"))
    rows = value.get("results")
    if not start or not end or start >= end or not isinstance(rows, list) or not rows:
        return ""
    entries = []
    for entry in rows:
        if not isinstance(entry, dict) or not all(isinstance(entry.get(k), str) and entry[k].strip()
                                                 for k in ("plan", "field", "reason")):
            continue
        n, limit, picked = entry.get("samples"), entry.get("formula"), entry.get("ai")
        if not (type(n) is int and n >= 6 and type(limit) is int and 1 <= limit <= 15840):
            continue
        if picked is None and entry["reason"].startswith("人工复核："):
            outcome = "需人工复核"
        elif type(picked) is int and limit <= picked <= 15840:
            outcome = f"AI 建议 {picked} 分钟"
        else:
            continue
        title = SECRET.sub("…", f'{entry["plan"]} · {entry["field"]}')
        note = SECRET.sub("…", entry["reason"])
        entries.append(f"{title}\n合格样本 {n} 条 · 全期公式 {limit} 分钟 · {outcome}\n{note}")
    if not entries:
        return "历史 AI 复核缓存无法核实。"
    return "\n\n".join([
        f"已保存的历史 AI 复核 · {start:%Y-%m-%d} 至 {end-DAY:%Y-%m-%d} · 共 {len(entries)} 项\n"
        "以下是当时的分析，日期可能与本次回测不同。只供查阅，不能作为当前拟写值。",
        *entries])


def _windows(db, account):
    """Use the longest contiguous block of closed days, preferring newer ties."""
    windows = []
    for (key,) in db.execute("SELECT key FROM evidence WHERE scope=? AND kind='window'", (account,)):
        version, begin, end, includes_tasks = json.loads(key)
        if version not in VERSIONS or includes_tasks is not True:
            continue
        low, high = moment(begin), moment(end)
        if low and high and low < high:
            windows.append((low, high, version, key))
    spans = []
    for low, high, *_ in sorted(windows):
        if spans and low <= spans[-1][1]:
            spans[-1][1] = max(high, spans[-1][1])
        else:
            spans.append([low, high])
    days = []
    for low, high in spans:
        first = low.replace(hour=0, minute=0, second=0, microsecond=0)
        if first < low:
            first += DAY
        end = high.replace(hour=0, minute=0, second=0, microsecond=0)
        days.append(((end - first).days, end))
    length, end = max(days, default=(0, None))
    if length < 2:
        return None
    start = end - length * DAY
    split = end - max(1, length // 3) * DAY
    return start, split, end, [w for w in windows if w[0] < end and w[1] > start]


def _evidence(db, account, span):
    """Join only whole matching snapshots. Conflicting overlaps disqualify a trigger."""
    start, _, end, windows = span
    records = {}
    owners = {}
    for low, high, version, key in windows:
        payload, = db.execute("SELECT payload FROM evidence WHERE scope=? AND kind='window' AND key=?",
                              (account, key)).fetchone()
        jobs, tasks, by_scene = json.loads(payload)
        for task in tasks:
            scene = task.get("taskUuid")
            when = moment(task.get("createTime"))
            if not scene or not when or not (low <= when <= high and start <= when < end):
                continue
            executions = by_scene.get(scene, [])
            ids = sorted(item["jobUuid"] for item in executions)
            for uid in ids:
                owner = owners.setdefault(uid, scene)
                if owner != scene:
                    records[owner] = records[scene] = None
            detail_key = json.dumps([version, scene, task.get("updateTime"), task.get("status"), ids])
            row = db.execute("SELECT payload FROM evidence WHERE scope=? AND kind='detail' AND key=?",
                             (account, detail_key)).fetchone()
            detail = json.loads(row[0]) if row else {}
            associated = {uid: jobs.get(uid, {}) for uid in ids}
            record = (task, detail, associated)
            if scene in records and records[scene] != record:
                records[scene] = None
            elif (len(set(ids)) != len(ids)
                  or (detail and sorted(job["jobUuid"] for job in detail.get("jobs", [])) != ids)
                  or any(job.get("sceneInstUuid") != scene or job.get("jobUuid") != uid
                         or job.get("isAdvancedTask") for uid, job in associated.items())
                  or any(item.get("sceneInstUuid") != scene or _has_retry(item)
                         or item.get("robotUuid") != associated[item["jobUuid"]].get("robotUuid")
                         or (item.get("status") and _status_exclusion(item["status"], "应用"))
                         for item in executions)):
                records[scene] = None
            else:
                records[scene] = record
    return records


def _plans(review, observations):
    result = {}
    for uid, saved in review.items():
        config = observations.get(uid, {})
        since = moment(config.get("since"))
        if (saved.get("enabled") is not True or not since or config.get("basisVersion") != 2
                or not saved.get("basis") or saved["basis"] != config.get("critical")):
            continue
        if saved.get("updateTime") and moment(saved["updateTime"]) != moment(config.get("updated")):
            continue
        fields = saved["fields"]
        targets = [field.get("target") or {} for field in fields]
        if not fields or any(t.get("plan_id") != uid for t in targets) or any(
                field.get("current") is None for field in fields):
            continue
        apps = [t["app_id"] for t in targets if t.get("app_id")]
        if len(apps) != len(fields) - 1 or len(set(apps)) != len(apps):
            continue
        plan = {"scheduleUuid": uid, "robots": [{"robotUuid": app} for app in apps]}
        result[uid] = since, plan
    return result


def _collect(records, review, plans, retries, split, end):
    samples = defaultdict(list)
    excluded = Counter()
    for record in records.values():
        if record is None:
            excluded["证据缺失或冲突"] += 1
            continue
        task, detail, jobs = record
        uid = task.get("sourceUuid") or task.get("scheduleUuid")
        trigger = moment(task["createTime"])
        if task.get("sourceType") not in ("period", "timer"):
            excluded["非计划触发"] += 1
            continue
        if (uid not in plans or task.get("scheduleUuid") not in (None, "", uid)
                or trigger < plans[uid][0]):
            excluded["停用、配置变更或身份待核实"] += 1
            continue
        if _has_retry(task) or _status_exclusion(task.get("status"), "任务"):
            excluded["异常、停止、未完成或重试"] += 1
            continue
        boundary = split if trigger < split else end
        rows, reason = verified_samples(task, detail, jobs, plans[uid][1], retries, as_of=boundary)
        if reason or not rows or any(sample.end >= boundary for _, _, sample in rows):
            excluded["执行跨期、重试或详情待核实"] += 1
            continue
        for app, _, sample in rows:
            samples[uid, app].append(sample)
        if task.get("executeScope") == review[uid].get("executeScope") == "any":
            first = min((s for _, _, s in rows), key=lambda s: s.start)
            samples[uid, ""].append(Sample(first.scene, first.job, trigger, trigger, first.start))
    return samples, excluded


def _summary(samples, review, split, wait):
    tested_plans = set()
    fields = trained = tested = exceeded = 0
    risks = []
    for (uid, app), group in samples.items():
        if wait != (app == ""):
            continue
        before = [s for s in group if s.triggered < split]
        after = [s for s in group if s.triggered >= split]
        if len(before) < 5 or not after:
            continue
        limit = formula(before, wait=wait)
        if not 1 <= limit <= 15840:
            continue
        tested_plans.add(uid)
        fields += 1
        trained += len(before)
        tested += len(after)
        over = [s for s in after if s.seconds > limit * 60]
        exceeded += len(over)
        if over:
            plan = review[uid]
            label = next(f["name"] for f in plan["fields"] if f["target"].get("app_id", "") == app)
            title = SECRET.sub("…", f'{plan["name"]} · {label}')
            peak = max(over, key=lambda s: s.seconds)
            minutes, seconds = divmod(int(peak.seconds), 60)
            risks.append(f"{title}  ·  {limit} 分钟，超限 {len(over)}/{len(after)} 次，"
                         f"最长 {minutes} 分 {seconds} 秒（{peak.triggered:%m-%d %H:%M} 触发）")
    kind = "首启等待" if wait else "应用执行"
    if not tested:
        return [f"{kind}  ·  无可回测字段。" + ("需计划与历史均确认任一机器执行。" if wait else "")]
    return [f"{kind}  ·  {len(tested_plans)} 个计划，{fields} 个字段",
            f"前期 {trained} 次，检验 {tested} 次，超限 {exceeded} 次（{exceeded/tested:.2%}），"
            f"涉及 {len(risks)} 个字段。", *sorted(risks)]


def build_replay_report() -> str:
    """Replay retained evidence only. No network, new cache entries or edits to the review."""
    try:
        account = scope()
        review = read_review()
        observations = read_json(OBSERVATIONS, {}, initialize=False)
        if not review or not observations or account != scope():
            return "缺少当前账号的计划快照或配置观察记录，请连接影刀并核对历史。"
        plans = _plans(review, observations)
        path = DATA_DIR / DATABASE
        if not path.is_file():
            return "本地尚无历史证据，请先核对历史。"
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            db.execute("BEGIN")
            span = _windows(db, account)
            if not span:
                return "当前账号缺少连续两个完整自然日的历史窗口，请先核对历史。"
            records = _evidence(db, account, span)
        start, split, end, _ = span
        samples, excluded = _collect(records, review, plans, _local_retry_ids(), split, end)
        lines = [
            f"北京时间 · 本地连续窗口 {start:%Y-%m-%d} 至 {end-DAY:%Y-%m-%d}",
            f"拟合至 {split-DAY:%Y-%m-%d}，{split:%Y-%m-%d} 起检验。每字段至少 5 次前期成功执行和 1 次后期成功执行。",
            f"去重后 {len(records)} 个任务，排除 {sum(excluded.values())} 个。"
            + "  ".join(f"{key} {n}" for key, n in sorted(excluded.items())),
            "", *_summary(samples, review, split, False), "", *_summary(samples, review, split, True),
            "", "使用同一配置下可核实的留存记录。缓存可能不完整，历史超限表示可能误停，"
            "仅用于回测，不代表实际误停或数据已交付。"
        ]
        return "\n".join(lines)
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        return "历史缓存或失败证据无法核实，已停止回测。请检查本地数据后重新核对历史。"
