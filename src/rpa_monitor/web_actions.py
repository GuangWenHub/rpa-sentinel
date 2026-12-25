"""Confirmed, single-job actions for the local Web service.

Only the action ledger crosses a restart. It contains IDs, a version digest,
short presentation labels and the disposition. No credentials, job inputs or
remote response bodies are written to it. Only the service may run tick().
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import json
import sqlite3
from time import monotonic, time
from uuid import UUID

from . import action_results, storage, web_connection
from .codex_ai import analyze
from .config import load_settings
from .recovery import is_pending
from .retry import manual_retry, chain_for
from .rules import is_loop_task, task_name
from .web_records import find_current, row_revision, _display, _objects
from .screenshots import analysis_image
from .yingdao import YingdaoClient, status_cn, OpenAPIError


# Public contracts, https://www.yingdao.com/yddoc/rpa/zh-CN/<id>
# query 710487379305533440, stop 710486342769258496, retry 710483153807343616,
# start 710488569666060288, job list 710485133474119680, enums 710460954567454720.
_DB = "web_actions.sqlite3"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS actions (
    ticket TEXT PRIMARY KEY, uid TEXT NOT NULL, kind TEXT NOT NULL, state TEXT NOT NULL,
    name TEXT NOT NULL, machine TEXT NOT NULL, version TEXT NOT NULL, epoch TEXT NOT NULL,
    created INTEGER NOT NULL, due INTEGER NOT NULL, wake INTEGER NOT NULL, note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS retry_targets (
    ticket TEXT PRIMARY KEY, app TEXT NOT NULL, client TEXT NOT NULL, attempt TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS repeat_sources (
    ticket TEXT PRIMARY KEY, scene TEXT NOT NULL, schedule TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS upcoming ON actions(state, wake);
CREATE INDEX IF NOT EXISTS by_execution ON actions(uid, state);
""" + action_results.SCHEMA
_CONFLICT = "原执行已变化，请刷新后再操作。"
_UNKNOWN = "结果待核实，请查影刀执行记录。系统不会自动重发。"
_BUSY = "正在巡检或处理其他请求，请稍后刷新再操作。"
_GRACE = 90_000
_DAY = 86_400_000
_IDLE = {"idle", "idle_again"}
_REPEATS = {"again", "idle_again"}
_REPEAT_STATES = {"异常", "已停止", "完成"}
_STATUSES = {"retry": {"异常"}, "idle": {"异常"}, "again": _REPEAT_STATES, "idle_again": _REPEAT_STATES,
             "stop": {"运行中", "等待调度"}}


class Rejected(ValueError):
    """Safe, user-facing message. Provider errors must never cross the bridge."""


def _now():
    return int(time() * 1000)


def _connect():
    db = sqlite3.connect(storage.DATA_DIR / _DB, timeout=3)
    db.row_factory = sqlite3.Row
    try:
        db.executescript(_SCHEMA)
        return db
    except BaseException:
        db.close()
        raise


def _wait_timeout(job):
    # The platform reports a terminal error without a run interval if the
    # robot never picked up its job. Missing timestamps alone prove nothing.
    return (status_cn(job.get("status")) == "异常" and not job.get("executionIssue")
            and job.get("startTime") in (None, "") and job.get("endTime") in (None, "")
            and str(job.get("remark") or "").strip().startswith("任务等待运行超时"))


def _wait_stamp(job):
    # The plugin calls this triggerTime. A job/query detail can have only createTime.
    raw = job.get("triggerTime") or job.get("createTime")
    try:
        if not isinstance(raw, str) or len(raw) < 19:
            raise ValueError()
        stamp = datetime.fromisoformat(raw).astimezone()
        if not 0 < stamp.timestamp() * 1000 <= _now():
            raise ValueError()
        return stamp.isoformat()
    except (OSError, OverflowError, ValueError):
        raise Rejected("无法核实等待超时的触发时间，请同步后核对。") from None


def _epoch(job):
    values = [status_cn(job.get("status")), job.get("jobUuid"), job.get("robotUuid"), job.get("robotClientUuid")]
    if _wait_timeout(job):
        # Missing keys, null and empty strings represent the same unstarted attempt.
        values.extend(("wait-timeout", _wait_stamp(job)))
    else:
        values.extend(job.get(k) for k in ("triggerTime", "startTime", "endTime"))
    value = json.dumps(values, ensure_ascii=False)
    return hashlib.sha256(value.encode()).hexdigest()


def _attempt(job):
    # Missing IDs in the original anomaly must not re-enable AI after manual acceptance.
    return _epoch(dict(job, robotUuid=None, robotClientUuid=None))


def reserved_for_manual(job):
    """A human's pending or unverified submission wins over background AI."""
    path = storage.DATA_DIR / _DB
    if not path.exists():
        return False
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            if db.execute("""SELECT 1 FROM actions WHERE uid=? AND
                (state IN ('waiting','sending','unknown') OR (state='accepted' AND epoch=?)) LIMIT 1""",
                          (job.get("jobUuid"), _epoch(job))).fetchone():
                return True
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='retry_targets'").fetchone():
                return False
            return db.execute("""SELECT 1 FROM actions JOIN retry_targets USING(ticket)
                WHERE uid=? AND state='accepted' AND attempt=? LIMIT 1""",
                              (job.get("jobUuid"), _attempt(job))).fetchone() is not None
    except (OSError, sqlite3.Error, Rejected):
        return True


def _ticket(value):
    if not isinstance(value, str):
        raise Rejected("操作编号缺失。")
    try:
        if str(UUID(value)) == value:
            return value
    except ValueError:
        pass
    raise Rejected("操作编号无效。")


def _due(spec, now):
    if not isinstance(spec, dict):
        raise Rejected("请选择时间。")
    if set(spec) == {"delay"}:
        value = spec["delay"]
        if isinstance(value, str) and len(value) <= 6 and value.isascii() and value.isdecimal():
            minutes = int(value)
            if 1 <= minutes <= 525600:
                return now + minutes * 60000
    elif set(spec) == {"date", "time"}:
        try:
            stamp = spec["date"] + " " + spec["time"]
            at = datetime.strptime(stamp, "%Y-%m-%d %H:%M")
            due = int(at.timestamp() * 1000)
            if now < due <= now + 365 * _DAY and datetime.fromtimestamp(due / 1000).strftime("%Y-%m-%d %H:%M") == stamp:
                return due
        except (TypeError, ValueError, OSError, OverflowError):
            pass
    raise Rejected("请填写未来 365 天内的有效时间或整数分钟。")


def _local(uid, version, kind, scheduled=False):
    if not isinstance(uid, str) or not uid or len(uid) > 200:
        raise Rejected("执行标识无效。")
    try:
        job, record = find_current(uid)
    except ValueError:
        raise Rejected(_CONFLICT) from None
    if row_revision(job, record) != version:
        raise Rejected(_CONFLICT)
    if kind == "analyze":
        if not record or record["job"].get("executionIssue") == "subtask_not_executed":
            raise Rejected("没有可分析的异常执行。")
        return record["job"]
    state = status_cn(job.get("status"))
    if state not in _STATUSES[kind] or (scheduled and kind == "stop" and state != "运行中"):
        raise Rejected("原执行已结束或不再满足操作条件。")
    if kind == "stop" and not job.get("robotUuid"):
        raise Rejected("无法确认应用身份。")
    if kind in ("retry", "idle"):
        if not record or not is_pending(record, include_unfocused=True):
            raise Rejected("异常已处理、已回收或不在异常账本中。")
        auto_retry = record.get("autoRetry")
        if isinstance(auto_retry, dict) and auto_retry.get("submission") == "unknown":
            raise Rejected("AI 自动重试结果待核实，请先同步并核对影刀记录。")
        latest = record.get("latestExecution") or {}
        if latest and (latest.get("jobUuid") != uid or status_cn(latest.get("status")) != "异常"):
            raise Rejected("发现其他重试或执行状态已变化。")
    if record and kind != "stop":
        latest = record.get("latestExecution") or {}
        origin = record["job"]
        if origin.get("robotUuid") and job.get("robotUuid") and origin["robotUuid"] != job["robotUuid"]:
            raise Rejected("运行记录与原异常的应用身份不一致，请先同步。")
        # A later attempt of the same execution may run on a different machine.
        same_attempt = all(job.get(k) and job[k] == origin.get(k) for k in ("startTime", "endTime"))
        if _wait_timeout(job):
            if any(origin.get(k) or latest.get(k) for k in ("startTime", "endTime")):
                raise Rejected("已发现实际执行时间，请同步最新执行。")
            stamp = _wait_stamp(job)
            if (origin.get("triggerTime") or origin.get("createTime")) and _wait_stamp(origin) != stamp:
                raise Rejected("原异常与等待超时的触发时间不一致，请同步。")
            same_attempt = True
        machine = origin.get("robotClientUuid") if same_attempt else None
        if machine and job.get("robotClientUuid") and machine != job["robotClientUuid"]:
            raise Rejected("运行记录与原异常的机器人不一致，请先同步。")
        if not job.get("robotUuid") or not job.get("robotClientUuid"):
            job = dict(job, _original_app=origin.get("robotUuid"), _original_machine=machine)
    if kind in ("retry", "idle"):
        _, chain = chain_for(uid)
        if chain.get("current_job_uuid") != uid:
            raise Rejected("已有新的执行，请核对最新执行记录。")
        if chain.get("history"):
            try:
                sent = datetime.fromisoformat(chain["history"][-1]["submitted_at"]).timestamp()
                ended = datetime.fromisoformat(job["endTime"]).timestamp()
            except (TypeError, KeyError, ValueError, OverflowError):
                raise Rejected("已有重试，尚未查到新的失败结果。") from None
            if sent >= ended:
                raise Rejected("此异常已有重试受理记录，请先同步。")
    if scheduled and kind == "stop" and not job.get("robotClientUuid"):
        raise Rejected("原机器人身份不完整，请到影刀控制台核对。")
    return job


def _check_detail(job, detail):
    if (detail.get("jobUuid") != job["jobUuid"] or detail.get("robotUuid") != job["robotUuid"]
            or status_cn(detail.get("status")) != status_cn(job["status"])):
        raise Rejected("影刀执行状态或应用身份已变化，请同步。")
    if job.get("robotClientUuid") and detail.get("robotClientUuid") != job["robotClientUuid"]:
        raise Rejected("原机器人与影刀当前返回的执行机器人不符。")
    if _wait_timeout(job):
        if not _wait_timeout(detail) or _wait_stamp(job) != _wait_stamp(detail):
            raise Rejected("影刀未确认同一次等待超时，请同步后核对。")
    for key in ("startTime", "endTime"):
        if (job.get(key) or "") != (detail.get(key) or ""):
            raise Rejected("执行时间已变化，请同步最新执行。")
    return detail


def _verify(client, job):
    return _check_detail(job, client.query_job(job["jobUuid"]))


def _bind(job, app, machine):
    # Only complete missing fields. Any conflicting local evidence invalidates this ticket.
    for key, value in (("robotUuid", app), ("robotClientUuid", machine)):
        if not isinstance(value, str) or not value.strip() or len(value) > 200:
            raise Rejected("影刀详情缺少应用或机器人 ID，请同步后重试。")
        if job.get(key) and job[key] != value:
            raise Rejected("应用或原机器人已变化，请同步后核对。")
    if ((job.get("_original_app") and job["_original_app"] != app)
            or (job.get("_original_machine") and job["_original_machine"] != machine)):
        raise Rejected("影刀详情与原异常身份不一致，请同步后核对。")
    return dict(job, robotUuid=app, robotClientUuid=machine)


def _resolve_target(job, *, repeat):
    # Read only by execution ID. Never infer an app or machine from its name.
    if not _wait_timeout(job):
        try:
            start, end = (datetime.fromisoformat(job[k]) for k in ("startTime", "endTime"))
            if end < start:
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise Rejected("原执行的起止时间不完整，请先同步再操作。") from None
    try:
        detail = YingdaoClient().query_job(job["jobUuid"])
    except Exception:
        raise Rejected("未能读取原执行详情，请检查影刀 API 连接和授权后重试。") from None
    if not isinstance(detail, dict):
        raise Rejected("影刀未返回有效的原执行详情，请先同步。")
    target = _bind(job, detail.get("robotUuid"), detail.get("robotClientUuid"))
    _check_detail(target, detail)
    if repeat:
        target = _pin_source(target, *_source(detail))
    return target


def _machine(client, job):
    uid = job["robotClientUuid"]
    device = client._post("/oapi/dispatch/v2/client/query", {"robotClientUuid": uid})["data"]
    if not isinstance(device, dict) or device.get("robotClientUuid") != uid:
        raise Rejected("无法核对原机器人身份。")
    return device


def _idle(client, job, device, detail):
    if device.get("status") != "idle":
        return False
    # Some idle machines retain a reference to the last completed/failed run.
    # Absence of queued work alone cannot prove that this reference is stale.
    ref = device.get("jobUuid")
    if ref is not None and ref != "":
        if not isinstance(ref, str) or not ref.strip() or len(ref) > 200:
            return False
        last = detail if ref == job["jobUuid"] else client.query_job(ref)
        if (not isinstance(last, dict) or last.get("jobUuid") != ref
                or last.get("robotClientUuid") != job["robotClientUuid"]
                or status_cn(last.get("status")) not in ("完成", "异常", "已停止")):
            return False
        # Only the exact timeout just verified by _verify may lack an end.
        # A different stale reference must still prove its completion.
        if not (ref == job["jobUuid"] and _wait_timeout(job) and _wait_timeout(last)):
            try:
                ended = datetime.fromisoformat(last["endTime"]).timestamp() * 1000
            except (KeyError, TypeError, ValueError, OverflowError, OSError):
                return False
            if not 0 < ended <= _now():
                return False
    # An idle client can still have a newly submitted job waiting in the queue.
    data = client._post("/oapi/dispatch/v2/job/list", {
        "robotClientUuid": job["robotClientUuid"],
        "statusList": ["created", "waiting", "running", "stopping"],
        "cursorDirection": "next", "cursorId": "", "size": 1, "queryApi": False,
    })["data"]
    return isinstance(data, dict) and data.get("dataList") == [] and data.get("hasData") is False


def _source(job):
    def one(*values):
        ids = [v for v in values if v not in (None, "")]
        if any(not isinstance(v, str) or not v.strip() or len(v) > 200 or v != ids[0] for v in ids):
            raise Rejected(_CONFLICT)
        return ids[0] if ids else ""
    return one(job.get("sceneInstUuid"), job.get("taskUuid")), one(job.get("scheduleUuid"))


def _pin_source(job, scene, schedule):
    current_scene, current_schedule = _source(job)
    if ((scene and current_scene and current_scene != scene)
            or (schedule and current_schedule and current_schedule != schedule)):
        raise Rejected(_CONFLICT)
    # A later list refresh may have dropped the instance IDs. They are only
    # lookup keys: the platform must still confirm the actual job below.
    return dict(job, sceneInstUuid=scene or current_scene, scheduleUuid=schedule or current_schedule)


def _plan_candidate(client, name):
    """Only narrow the history filter. A name never establishes membership."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError()
    candidates = []
    for enabled in (True, False):
        seen, total = set(), None
        for number in range(1, 11):
            result = client._post("/oapi/dispatch/v2/schedule/list", {
                "enabled": enabled, "page": number, "size": 100,
            })
            expected, rows = result["page"]["total"], result["data"]
            if (type(expected) is not int or not isinstance(rows, list)
                    or (total is not None and total != expected)):
                raise ValueError()
            total = expected
            for row in rows:
                sid = row["scheduleUuid"]
                if not isinstance(sid, str) or not sid.strip() or sid in seen:
                    raise ValueError()
                seen.add(sid)
                if row["scheduleName"] == name:
                    candidates.append(sid)
            if len(seen) == total:
                break
            if not rows or len(seen) > total:
                raise ValueError()
        else:
            raise ValueError()
    if len(candidates) != 1:
        raise ValueError()
    return candidates[0]


def _historical_task(client, job, scene, schedule, begin, end, link):
    # task/newest/list omits the previous instance after a later trigger.
    # Use only the opted-in patrol channel, never the plan editor or another account.
    if web_connection.connection_mode(load_settings()) == "key":
        raise Rejected("原任务已不在最新列表，需连接配套插件并允许读取巡检历史以核实空参数。")
    plan = schedule or _plan_candidate(client, job.get("taskName"))
    try:
        with web_connection.patrol_client({"yingdao_connection": "plugin"}, None, link) as reader:
            pair = reader.scheduled_instance(begin, end, plan, scene, job["jobUuid"])
    except (OSError, RuntimeError, ValueError):
        raise Rejected("无法读取原任务历史，请检查插件连接和巡检历史授权。") from None
    if not pair:
        raise ValueError()
    task, run = pair
    if (task.get("taskUuid") != scene or run.get("jobUuid") != job["jobUuid"]
            or run.get("sceneInstUuid") != scene or task.get("sourceUuid") not in (None, "", plan)
            or task.get("scheduleUuid") not in (None, "", plan)
            or run.get("triggerTime") not in (None, "", job["triggerTime"])
            or (run.get("robotUuid") and run["robotUuid"] != job["robotUuid"])
            or run.get("robotClientUuid") != job["robotClientUuid"]
            or status_cn(run.get("jobStatus") or run.get("status")) != status_cn(job["status"])
            or any((run.get(k) or "") != (job.get(k) or "") for k in ("startTime", "endTime"))):
        raise ValueError()
    # The signed patrol projection omits sourceUuid. Both the plan-filtered
    # task lookup and the OpenAPI plan-filtered job lookup must match.
    return dict(task, sourceUuid=plan), run


def _verify_no_inputs(client, job, detail, link=None):
    """An empty parameter object alone is never evidence of a parameterless app."""
    unavailable = "原输入为空，无法核实原计划和应用是否无参数，未再次执行。"
    scene, schedule = _source(_pin_source(detail, *_source(job)))
    if not scene or detail.get("robotParams") != {}:
        raise Rejected(unavailable)
    try:
        trigger = datetime.fromisoformat(job["triggerTime"])
        if not 0 < trigger.timestamp() * 1000 <= _now():
            raise ValueError()
        begin, end = [(trigger + timedelta(seconds=n)).strftime("%Y-%m-%d %H:%M:%S") for n in (-1, 1)]
        matches = [t for t in client.iter_task_runs(begin, end, lambda: None) if t["taskUuid"] == scene]
        if len(matches) > 1:
            raise ValueError()
        if matches:
            task, history_run = matches[0], None
        else:
            task, history_run = _historical_task(client, job, scene, schedule, begin, end, link)
        sid = task["sourceUuid"]
        if (not isinstance(sid, str) or not sid.strip() or len(sid) > 200
                or task.get("sourceType") not in ("period", "timer")
                or datetime.fromisoformat(task["createTime"]) != trigger or (schedule and sid != schedule)):
            raise ValueError()
        schedule = sid
        # Prove membership by execution ID, never by an application or plan name.
        page = client._post("/oapi/dispatch/v2/job/list", {
            "scheduleUuid": schedule, "triggerTimeBegin": begin, "triggerTimeEnd": end,
            "cursorDirection": "next", "cursorId": "", "size": 100, "queryApi": False,
        })["data"]
        runs = [r for r in page["dataList"] if r["jobUuid"] == job["jobUuid"]]
        if page.get("hasData") is not False or len(runs) != 1 or runs[0]["triggerTime"] != job["triggerTime"]:
            raise ValueError()
        _check_detail(job, runs[0])
        for item in (job, task, detail, runs[0], history_run):
            if item is None:
                continue
            _pin_source(item, scene, schedule)
            if (item.get("sourceType") not in (None, "", "period", "timer")
                    or item.get("sourceUuid") not in (None, "", schedule)
                    or item.get("robotParams") not in (None, {})
                    or any(k in item for k in ("inputs", "inputParams", "params"))):
                raise ValueError()
        plan = client._post("/oapi/dispatch/v2/schedule/detail", {"scheduleUuid": schedule})["data"]
        apps = [r for r in plan["robotList"] if r["robotUuid"] == job["robotUuid"]]
        if (plan["scheduleUuid"] != schedule
                or not datetime.fromisoformat(plan["createTime"]) <= datetime.fromisoformat(plan["updateTime"]) <= trigger
                or not any(c["uuid"] == job["robotClientUuid"] for c in plan["robotClientList"])
                or len(apps) != 1 or apps[0].get("supportParam") is not False
                or any(apps[0].get(k) not in (None, {}, []) for k in ("robotParams", "params", "inputs", "inputParams"))):
            raise ValueError()
        return history_run is not None
    except Rejected:
        raise
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError):
        raise Rejected(unavailable) from None


def _repeat(detail, device, ticket):
    # job/start launches a *single* application, never an entire schedule.
    account = device.get("accountName") or device.get("robotClientName")
    if (not isinstance(account, str) or not account.strip() or account != detail.get("robotClientName")
            or device.get("robotClientName") != account):
        raise Rejected("机器人账号不明确，不能启动独立执行。")
    params = detail.get("robotParams")
    inputs = params.get("inputs") if isinstance(params, dict) else None
    if not isinstance(inputs, list):
        raise Rejected("原记录没有明确的输入清单，无法区分无参数与缺失参数。")
    names = set()
    for item in inputs:
        if (not isinstance(item, dict) or set(item) != {"name", "type", "value"}
                or not all(isinstance(v, str) for v in item.values())
                or item["type"] not in {"int", "float", "bool", "str"}
                or not item["name"] or item["name"] in names
                or item["value"] in {"***", "******", "[已遮盖]", "[已脱敏]"}):
            raise Rejected("原执行包含文件、隐藏或不支持的输入，未再次执行。")
        names.add(item["name"])
    if len(json.dumps(inputs, ensure_ascii=False).encode()) > 8000:
        raise Rejected("原输入超出安全传输范围。")
    return {"accountName": account, "robotUuid": detail["robotUuid"],
            "params": inputs, "idempotentUuid": ticket}


def _submit(client, job, kind, ticket, payload):
    uid = job["jobUuid"]
    if kind == "stop":
        client._post("/oapi/dispatch/v2/job/stop", {"jobUuid": uid}, require_data=False)
        return "已受理停止请求，请同步核对结果。", uid
    if kind in _REPEATS:
        data = client._post("/oapi/dispatch/v2/job/start", payload)["data"]
        new_id = data.get("jobUuid")
        if not isinstance(new_id, str) or not new_id or new_id == uid or len(new_id) > 200:
            raise RuntimeError()
        return "已受理独立执行，执行 ID " + new_id, new_id
    if kind not in ("retry", "idle"):
        raise Rejected("未知操作，未提交。")
    result = manual_retry(job, load_settings(), client=client)
    if result.get("accepted") is not True:
        raise RuntimeError()
    return "已受理原异常重试，请同步核对结果。", result.get("new_job_uuid") or uid


def _analyze(uid, version):
    job = _local(uid, version, "analyze")
    if is_loop_task(task_name(job), load_settings().get("loop_task_names", ())):
        raise Rejected("循环任务按设置跳过 AI 分析。")
    screen = analysis_image(job)
    evidence = {key: _display(job.get(key), 1200) for key in (
        "taskName", "robotName", "robotClientName", "remark", "message", "status", "statusCn",
        "triggerTime", "updateTime")}
    evidence["jobUuid"] = uid
    try:
        result = analyze(evidence, screen)
    except Exception:
        raise Rejected("AI 分析失败，请核对所选模型的连接、额度与权限。未重试任务。") from None
    with storage.anomaly_transaction():
        rows = list(_objects("anomalies.ndjson"))
        found = [r for r in rows if r["job"].get("jobUuid") == uid]
        if len(found) != 1 or found[0]["job"] != job or row_revision(job, found[0]) != version:
            raise Rejected("分析期间异常记录已变化，未覆盖现有结果。")
        found[0].update(analysis=result, aiState="done", nextAiAttempt="")
        storage.write_ndjson("anomalies.ndjson", rows)
    return {"message": "AI 分析已保存，未启动重试。", "summary": _display(result.get("summary"), 500),
            "suggestions": [_display(item) for item in result.get("suggestions", [])[:6]]}


def _set(db, ticket, state, note, wake=0):
    with db:
        db.execute("UPDATE actions SET state=?, note=?, wake=? WHERE ticket=?", (state, note, wake, ticket))
    return {"state": state, "message": note}


def _dispatch(db, item, scheduled, busy=None, *, link=None):
    ticket, uid, kind = item["ticket"], item["uid"], item["kind"]
    idle = kind in _IDLE
    now = _now()
    if idle and now >= item["created"] + _DAY:
        return _set(db, ticket, "skipped", "24 小时内没有确认空闲，已失效。")
    if not idle and now > item["due"] + _GRACE:
        return _set(db, ticket, "skipped", "错过触发时间，未补发。")
    try:
        binding = db.execute("SELECT app,client FROM retry_targets WHERE ticket=?", (ticket,)).fetchone()

        source = db.execute("SELECT scene,schedule FROM repeat_sources WHERE ticket=?", (ticket,)).fetchone()

        def current_target():
            job = _local(uid, item["version"], kind, scheduled)
            if binding:
                job = _bind(job, *binding)
            if source:
                job = _pin_source(job, *source)
            if _epoch(job) != item["epoch"]:
                raise Rejected(_CONFLICT)
            return job

        job = current_target()
        machine = job.get("robotClientUuid")
        if idle and busy is not None and machine in busy:
            return _set(db, ticket, "waiting", "等待原机器人队列更新。", _now() + 30000)
        client = YingdaoClient()
        device = _machine(client, job) if scheduled or kind in _REPEATS else None
        if idle and device.get("status") != "idle":
            return _set(db, ticket, "waiting", "等待原机器人在线并空闲。", _now() + 30000)
        detail = _verify(client, job)
        if kind in _REPEATS:
            _pin_source(detail, *_source(job))
        used_history = False
        if kind in _REPEATS and detail.get("robotParams") == {}:
            # Avoid opening the browser bridge on every poll of a still-busy queue.
            if idle and not _idle(client, job, device, detail):
                return _set(db, ticket, "waiting", "等待原机器人队列清空。", _now() + 30000)
            used_history = _verify_no_inputs(client, job, detail, link)
            detail = dict(detail, robotParams={"inputs": []})
            # Plan verification can take several requests. Refresh the machine before dispatch.
            device = _machine(client, job)
        if device and device.get("status") not in {"running", "allocated", "idle"}:
            if idle:
                return _set(db, ticket, "waiting", "等待原机器人在线并空闲。", _now() + 30000)
            raise Rejected("机器人离线或状态未知，未执行。")
        payload = _repeat(detail, device, ticket) if kind in _REPEATS else None
        if idle and not _idle(client, job, device, detail):
            return _set(db, ticket, "waiting", "等待确认原机器人无在途任务且队列为空。", _now() + 30000)
        # No anomaly lock spans a network call. Repeat the local version check
        # immediately before durably marking the request as in flight.
        with storage.anomaly_transaction():
            current_target()
            if used_history and web_connection.connection_mode(load_settings()) == "key":
                raise Rejected("核对期间已关闭插件连接，未再次执行。")
            checked_at = _now()
            if (checked_at >= item["created"] + _DAY if idle else checked_at > item["due"] + _GRACE):
                raise Rejected("核对超出触发时间，未补发。")
            _set(db, ticket, "sending", _UNKNOWN)
    except Rejected as exc:
        return _set(db, ticket, "skipped", str(exc))
    except Exception:
        if idle:
            return _set(db, ticket, "waiting", "无法核实空闲状态，稍后重新核对。", _now() + 60000)
        return _set(db, ticket, "skipped", "无法核实影刀执行状态或连接，未发送。")
    # Never replay an in-flight request, including a process crash between
    # acceptance and saving the receipt. An HTTP timeout is not a rejection.
    try:
        if busy is not None:
            busy.add(machine)
        sent = _now()
        message, target = _submit(client, job, kind, ticket, payload)
    except OpenAPIError as exc:
        if exc.auth or exc.expired or exc.limited or (exc.code and 400 <= int(exc.code) < 500 and not exc.transient):
            return _set(db, ticket, "rejected", "影刀未受理，请核对授权和任务状态。")
        return _set(db, ticket, "unknown", _UNKNOWN)
    except Exception:
        return _set(db, ticket, "unknown", _UNKNOWN)
    # Persist the receipt and binding atomically. The execution result must
    # never replace the accepted disposition used by duplicate protection.
    with db:
        action_results.bind(db, ticket, target, sent, detail, _now())
        db.execute("UPDATE actions SET state='accepted', note=?, wake=0 WHERE ticket=?", (message, ticket))
    return {"state": "accepted", "message": message}


class WebActions:
    """Writes are serialized across the patrol, sync, timers and browsers."""

    def __init__(self):
        self.results = action_results.Results()
        self.link = None

    def handle(self, route, body):
        if route not in ("schedules", "cancel-schedule", "action", "schedule", "analyze") or not isinstance(body, dict):
            raise ValueError("操作无效。")
        try:
            if route == "schedules":
                storage.DATA_DIR.mkdir(parents=True, exist_ok=True)
                with closing(_connect()) as db:
                    rows = db.execute("""SELECT ticket, uid, kind, name, machine, created, due, note,
                        CASE state WHEN 'sending' THEN 'unknown' ELSE state END AS state FROM actions
                        ORDER BY (state='waiting') DESC, created DESC LIMIT 150""")
                    items = [dict(row) for row in rows]
                    self.results.read(db, items, body.get("refresh") is True, YingdaoClient, _now())
                    return {"items": items}
            if body.get("confirmed") is not True:
                raise Rejected("请确认本次操作。")
            with storage.operation_lock("execution_sync") as ready:
                if not ready:
                    raise Rejected(_BUSY)
                if route == "analyze":
                    return _analyze(body.get("id"), body.get("revision"))
                ticket = _ticket(body.get("ticket"))
                with closing(_connect()) as db:
                    if route == "cancel-schedule":
                        with db:
                            match = db.execute("UPDATE actions SET state='cancelled', note='已撤销，不再执行。' "
                                               "WHERE ticket=? AND state='waiting'", (ticket,))
                            if not match.rowcount:
                                raise Rejected("该计划已触发或已撤销。")
                        return {"message": "已撤销定时操作。"}
                    return self._create(db, ticket, body, route == "schedule")
        except Rejected as exc:
            if "batchEpoch" in body and route in ("action", "schedule", "analyze"):
                # Only confirmed pre-dispatch refusals are safe to skip and continue.
                return {"state": "blocked" if str(exc) == _BUSY or route == "analyze" else "skipped",
                        "message": str(exc)}
            raise
        except Exception:
            raise ValueError("无法确认操作结果，请刷新记录并检查本机存储，勿重复提交。") from None

    def _create(self, db, ticket, body, scheduled):
        uid, version, kind = body.get("id"), body.get("revision"), body.get("kind")
        if not isinstance(kind, str) or kind not in _STATUSES or (kind in _IDLE and not scheduled):
            raise Rejected("请选择有效操作。")
        now = _now()
        if db.execute("SELECT 1 FROM actions WHERE ticket=?", (ticket,)).fetchone():
            raise Rejected("已收到此操作，请查看定时管理。")
        due = _due(body.get("time"), now) if scheduled and kind not in _IDLE else now
        job = _local(uid, version, kind, scheduled)
        if body.get("state") != status_cn(job.get("status")):
            raise Rejected(_CONFLICT)
        # Old unstarted tickets may predate the normalized wait-timeout epoch.
        if db.execute("""SELECT 1 FROM actions WHERE uid=? AND
                      (state='waiting' OR (? AND state IN ('sending','unknown','accepted') AND kind IN ('retry','idle')))""",
                      (uid, kind in ("retry", "idle") and _wait_timeout(job))).fetchone():
            raise Rejected("已有预约或提交记录，请先核对最新执行结果。")
        source = _source(job) if kind in _REPEATS else None
        bind_target = kind != "stop" and (
            not job.get("robotUuid") or not job.get("robotClientUuid") or _wait_timeout(job))
        if bind_target:
            job = _resolve_target(job, repeat=kind in _REPEATS)
            if kind in _REPEATS:
                source = _source(job)
            # The read may have taken time. Recheck the user's selection before enqueueing.
            fresh = _local(uid, version, kind, scheduled)
            if source:
                source = _source(_pin_source(fresh, *source))
            if _epoch(_bind(fresh, job["robotUuid"], job["robotClientUuid"])) != _epoch(job):
                raise Rejected(_CONFLICT)
        epoch = _epoch(job)
        if db.execute("""SELECT 1 FROM actions LEFT JOIN retry_targets USING(ticket)
                      LEFT JOIN action_results USING(ticket)
                      WHERE uid=? AND (epoch=? OR attempt=?) AND (state IN ('sending','unknown')
                      OR (state='accepted' AND (kind NOT IN ('again','idle_again') OR
                          COALESCE(receipt, CASE WHEN kind='idle_again' THEN ? ELSE due END)>?)))""",
                      (uid, epoch, _attempt(job), now, now - _GRACE)).fetchone():
            raise Rejected("已有预约或提交记录，请先核对最新执行结果。")
        if scheduled and db.execute("SELECT COUNT(*) FROM actions WHERE state='waiting'").fetchone()[0] >= 100:
            raise Rejected("已有 100 个待触发操作，请先处理已有预约。")
        with db:
            db.execute("""INSERT INTO actions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (ticket, uid, kind, "waiting" if scheduled else "checking", _display(task_name(job), 160),
                        _display(job.get("robotClientName"), 100), version, epoch, now, due, due,
                        "等待原机器人空闲。" if kind in _IDLE else "等待触发。" if scheduled else "核对中断，未提交。"))
            if source and any(source):
                db.execute("INSERT INTO repeat_sources VALUES (?,?,?)", (ticket, *source))
            if bind_target:
                db.execute("INSERT INTO retry_targets VALUES (?,?,?,?)",
                           (ticket, job["robotUuid"], job["robotClientUuid"], _attempt(job)))
        if scheduled:
            return {"state": "waiting", "message": "已添加，可在定时管理查看或撤销。"}
        row = db.execute("SELECT * FROM actions WHERE ticket=?", (ticket,)).fetchone()
        return _dispatch(db, row, False, link=self.link)

    def tick(self):
        """Handle at most five due items and yield between jobs to other work.

        A single slow network request can overrun the round. In that case we
        start no further requests. Re-check each ticket after acquiring the
        cross-process lease so cancellation or a concurrent tick wins safely.
        """
        if not (storage.DATA_DIR / _DB).exists():
            return
        deadline = monotonic() + 12
        busy = set()
        result = None
        with closing(_connect()) as db:
            due = db.execute("""SELECT ticket FROM actions WHERE state='waiting' AND wake<=?
                ORDER BY (kind IN ('idle','idle_again')), wake, created LIMIT 5""", (_now(),)).fetchall()
            for candidate in due:
                if monotonic() >= deadline:
                    break
                with storage.operation_lock("execution_sync") as acquired:
                    if not acquired:
                        break
                    row = db.execute("""SELECT * FROM actions WHERE ticket=? AND
                        state='waiting' AND wake<=?""", (candidate["ticket"], _now())).fetchone()
                    if not row:
                        continue
                    # Both idle modes share a per-round guard keyed by verified machine ID.
                    result = _dispatch(db, row, True, busy, link=self.link)
        return result
