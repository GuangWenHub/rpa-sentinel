"""Local Web console projections. The existing ledgers remain authoritative.

SQLite holds only bounded display fields, never screenshots, API responses or
raw analysis. Each source has its own generation so marking one exception does
not require reading the large execution array again.
"""
from __future__ import annotations

import base64
from contextlib import closing
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading

from . import storage
from .config import normalize_loop_task_names
from .execution_history import read_history
from .rules import apply_handling_status, is_loop_task, task_name
from .yingdao import status_cn

_ANOMALIES = "anomalies.ndjson"
_RECYCLE = "recycle_bin.ndjson"
_RUNS = "run_records.json"
_MARKS = {"待处理": "pending", "已解决": "resolved", "无需处理": "ignored"}
_LABELS = {v: k for k, v in _MARKS.items()}
_STATES = {"完成", "运行中", "等待调度", "停止中", "已停止", "异常"}
_MAX_IMAGE = 8 * 1024 * 1024
_BAD_DATA = "本地记录格式异常，请核对原始文件。"
_CONFLICT = "记录已变化，请刷新并核对后再操作。"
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


def _objects(name):
    path = storage.DATA_DIR / name
    if not path.exists():
        return
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if line.strip():
                row = json.loads(line)
                if not isinstance(row, dict) or not isinstance(row.get("job"), dict):
                    raise ValueError(_BAD_DATA)
                yield row


def iter_executions():
    """Stream the JSON array without a second copy of a multi-MB ledger."""
    path = storage.DATA_DIR / _RUNS
    if not path.exists():
        return
    with path.open(encoding="utf-8-sig") as stream:
        decoder = json.JSONDecoder()
        buf, pos = "", 0

        def peek():
            nonlocal buf, pos
            while True:
                while pos < len(buf) and buf[pos].isspace():
                    pos += 1
                if pos < len(buf):
                    return buf[pos]
                buf, pos = stream.read(65536), 0
                if not buf:
                    return ""

        if peek() != "[":
            raise ValueError(_BAD_DATA)
        pos += 1
        first = True
        while peek() != "]":
            if not first:
                if peek() != ",":
                    raise ValueError(_BAD_DATA)
                pos += 1
            first = False
            if peek() != "{":
                raise ValueError(_BAD_DATA)
            while True:
                try:
                    row, pos = decoder.raw_decode(buf, pos)
                    break
                except json.JSONDecodeError:
                    part = stream.read(65536)
                    if not part or len(buf) - pos > 16 * 1024 * 1024:
                        raise ValueError(_BAD_DATA) from None
                    buf, pos = buf[pos:] + part, 0
            yield row
        pos += 1
        if peek():
            raise ValueError(_BAD_DATA)


def _uid(job):
    uid = job.get("jobUuid")
    if not isinstance(uid, str) or not uid.strip() or len(uid) > 200:
        raise ValueError(_BAD_DATA)
    return uid


def row_revision(job, record=None):
    """Use one revision for both the anomaly card and its run in the table."""
    if record is not None:
        # Routine rechecks update lastSeenAt without changing the user's choice.
        version = [_uid(record["job"]), record.get("handlingStatus"), record.get("resolved"),
                   record.get("handlingUpdatedAt"), record.get("recycledAt"), record.get("firstSeenAt")]
    else:
        version = [_uid(job), job.get("triggerTime"), job.get("status"), job.get("updateTime")]
    return hashlib.sha256(json.dumps(version, ensure_ascii=False).encode()).hexdigest()


def find_current(uid):
    """Return fresh, private source data for server-side action checks only."""
    with storage.anomaly_transaction():
        if any(_uid(row["job"]) == uid for row in _objects(_RECYCLE)):
            raise ValueError("记录已回收。")
        jobs = [job for job in iter_executions() if _uid(job) == uid]
        issues = [row for row in _objects(_ANOMALIES) if _uid(row["job"]) == uid]
        if len(jobs) != 1 or len(issues) > 1:
            raise ValueError(_CONFLICT)
        return jobs[0], issues[0] if issues else None


def _screen_path(job):
    uid = _uid(job)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", uid) or not job.get("screenshotPath"):
        return None
    # Never resolve a client- or ledger-supplied UNC path. Only inspect the
    # expected local file after exact matching against the producer's contract.
    root = storage.DATA_DIR / "screenshots"
    expected = root / (uid + ".png")
    if Path(str(job["screenshotPath"])) != expected:
        return None
    try:
        if (root.resolve(strict=True) != storage.DATA_DIR.resolve() / "screenshots"
                or expected.resolve(strict=True) != root.resolve() / expected.name):
            return None
        info = expected.stat()
        if info.st_nlink == 1 and 0 < info.st_size <= _MAX_IMAGE and expected.is_file():
            return expected
    except (OSError, RuntimeError):
        pass
    return None


def _image(uid):
    with storage.anomaly_transaction():
        matches = [r["job"] for r in _objects(_ANOMALIES) if _uid(r["job"]) == uid]
        path = _screen_path(matches[0]) if len(matches) == 1 else None
        if not path:
            raise ValueError("截图不可用或已回收。")
        with path.open("rb") as stream:
            raw = stream.read(_MAX_IMAGE + 1)
    mime = "png" if raw.startswith(b"\x89PNG\r\n\x1a\n") else "jpeg" if raw.startswith(b"\xff\xd8\xff") else ""
    if not mime or len(raw) > _MAX_IMAGE:
        raise ValueError("只支持 8 MiB 以内的 PNG 或 JPEG 截图。")
    return {"image": "data:image/" + mime + ";base64," + base64.b64encode(raw).decode("ascii")}


def _handling(row):
    status = row.get("handlingStatus") or ("resolved" if row.get("resolved") else "pending")
    if status not in _LABELS:
        raise ValueError(_BAD_DATA)
    return _LABELS[status]


def _mark(body):
    uid = body["id"]
    mark = body.get("mark")
    if not isinstance(mark, str) or mark not in (*_MARKS, "回收站", "恢复"):
        raise ValueError("请选择有效的处理方式。")
    restoring = mark == "恢复"
    source, dest = (_RECYCLE, _ANOMALIES) if restoring else (_ANOMALIES, _RECYCLE)
    with storage.anomaly_transaction():
        rows = list(_objects(source))
        matches = [r for r in rows if _uid(r["job"]) == uid]
        if len(matches) != 1:
            raise ValueError(_CONFLICT)
        record = matches[0]
        job = record["job"]
        if body.get("revision") != row_revision(job, record):
            raise ValueError(_CONFLICT)
        others = list(_objects(dest))
        if any(_uid(r["job"]) == uid for r in others):
            raise ValueError(_CONFLICT)
        if mark in _MARKS:
            apply_handling_status(rows, uid, _MARKS[mark])
            storage.write_ndjson(source, rows)
        else:
            record = dict(record)
            if restoring:
                record.pop("recycledAt", None)
                record.pop("recycleReason", None)
                mark = _handling(record)
                record["handlingUpdatedAt"] = datetime.now().astimezone().isoformat()
            else:
                record["recycledAt"] = datetime.now().astimezone().isoformat()
            # Destination first: a crash can leave a detectable duplicate, never
            # a missing record. On normal write failure undo the first write.
            storage.write_ndjson(dest, [*others, record])
            try:
                storage.write_ndjson(source, [row for row in rows if row is not matches[0]])
            except OSError:
                storage.write_ndjson(dest, others)
                raise
    return {"ok": True, "id": uid, "mark": mark, "revision": row_revision(job, record)}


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


def _attempt(job):
    if status_cn(job.get("status")) != "异常" or job.get("executionIssue"):
        return None
    start, end = _millis(job.get("startTime")), _millis(job.get("endTime"))
    if 0 < start < end:
        return (_uid(job), start, end)
    return None


def _with_note(job, notes):
    """Enrich only the in-memory projection. A later retry may reuse the ID."""
    if not notes:
        return job
    uid = _uid(job)
    events = job.get("failureEvents") or []
    if events:
        for event in events:
            key = (uid, event.get("start"), event.get("end"))
            if key in notes and not event.get("summary") and not event.get("issue"):
                event["summary"] = notes[key]
    key = _attempt(job)
    if key in notes and not _failure_text(job):
        job["remark"] = notes[key]
    return job


def cache_failure_detail(uid, detail):
    """Local repair only, never accept an arbitrary browser-provided message or mutate ledgers."""
    key = _attempt(detail)
    if not key or key[0] != uid:
        raise ValueError("详情身份或异常起止时间不完整")
    summary = _failure_text(detail)
    if not summary or summary == "…":
        raise ValueError("详情未提供可显示的错误说明")
    with storage.anomaly_transaction():
        job, issue = find_current(uid)
        if not issue or _attempt(job) != key or _attempt(issue["job"]) != key:
            raise ValueError("仅可补充本机能核对的同一次失败")
        for source in (job, issue["job"]):
            for field in ("robotUuid", "robotClientUuid"):
                if source.get(field) and source[field] != detail.get(field):
                    raise ValueError("执行身份不一致")
            events = source.get("failureEvents") or []
            if _failure_text(source) or (events and (len(events) != 1 or events[0].get("summary")
                    or events[0].get("issue") or (uid, events[0].get("start"), events[0].get("end")) != key)):
                raise ValueError("已有摘要或存在多次尝试，不覆盖")
        with closing(sqlite3.connect(storage.DATA_DIR / "web_records.sqlite3")) as db, db:
            db.executescript(_SCHEMA)
            added = db.execute("INSERT OR IGNORE INTO failure_notes VALUES (?,?,?,?)", (*key, summary)).rowcount
            if added:
                db.execute("DELETE FROM generation WHERE kind='runs'")
            return bool(added)


def _base(job, loops, record=None, fact=None):
    uid = _uid(job)
    name = task_name(job)
    triggered = _millis(job.get("triggerTime")) or _millis((record or {}).get("firstSeenAt"))
    start, end = _millis(job.get("startTime")), _millis(job.get("endTime"))
    state = status_cn(job.get("status") or job.get("statusCn"))
    if state not in _STATES:
        state = "未知"
    failed = 0
    origin = ((fact or job.get("firstFailure") or {}).get("job") or {})
    if origin.get("jobUuid") == uid and status_cn(origin.get("status")) == "异常":
        failed = _millis(origin.get("endTime")) or _millis(origin.get("triggerTime")) or triggered
    elif state == "异常" or job.get("executionIssue") or record is not None:
        failed = end or triggered
    streak = str(job.get("consecutiveErrorCount") or 0)
    advanced = bool(job.get("isAdvancedTask") or (not job.get("taskName") and job.get("robotName")))
    summary = _display(_failure_text(job)) if failed else ""
    return (uid, triggered, failed, _display(name, 240) or "未命名任务", _display(job.get("robotClientName"), 100),
            (end - start) // 1000 if start and end >= start else 0, state, advanced,
            int(streak) if streak.isdecimal() and len(streak) < 9 else 0, summary,
            is_loop_task(name, loops), row_revision(job, record))


def _run_values(loops, db):
    facts = read_history()
    notes = {(uid, start, end): _display(summary, 650) for uid, start, end, summary
             in db.execute("SELECT id,started,ended,summary FROM failure_notes")}
    for job in iter_executions():
        _with_note(job, notes)
        fact = facts.pop(_uid(job), None)
        yield (*_base(job, loops, fact=fact), 1)
    # Keep verified original failures visible to the heatmap after source
    # compaction. They are not live execution targets.
    for uid, fact in facts.items():
        if _uid(fact["job"]) != uid or status_cn(fact["job"].get("status")) != "异常":
            raise ValueError(_BAD_DATA)
        yield (*_base(fact["job"], loops), 0)


def _issue_values(loops):
    for source in (_ANOMALIES, _RECYCLE):
        for record in _objects(source):
            job = record["job"]
            recycled = source == _RECYCLE
            mark = "回收站" if recycled else _handling(record)
            ai = record.get("analysis") or {}
            pieces = [_display(ai.get("summary"), 220)]
            for key, label in (("likely_causes", "可能原因"), ("suggestions", "建议")):
                choices = ai.get(key)
                if isinstance(choices, list) and choices:
                    detail = "；".join(filter(None, (_display(s, 110) for s in choices[:2])))
                    if detail:
                        pieces.append(f"{label}：{detail}")
            retry = record.get("autoRetry")
            if isinstance(retry, dict) and retry.get("submission") in ("unknown", "failed"):
                pieces.insert(0, "自动重试结果待核实，请先同步" if retry["submission"] == "unknown" else "自动重试未受理")
            text = " · ".join(filter(None, pieces))
            if not text and record.get("aiState") == "failed_waiting":
                text = "分析失败，待人工判断"
            latest = record.get("latestExecution") or {}
            phase = status_cn(latest.get("status"))
            yield (*_base(job, loops, record), mark, int(bool(record.get("needsAttention"))), text,
                   phase if phase in _STATES else "", not recycled and bool(_screen_path(job)))


_COLUMNS = """id TEXT PRIMARY KEY, triggered INTEGER, failed INTEGER, name TEXT, robot TEXT,
    duration INTEGER, state TEXT, advanced INTEGER, streak INTEGER, summary TEXT,
    loop INTEGER, revision TEXT"""
_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS generation (kind TEXT PRIMARY KEY, stamp TEXT);
CREATE TABLE IF NOT EXISTS failure_notes (
    id TEXT, started INTEGER, ended INTEGER, summary TEXT, PRIMARY KEY(id,started,ended));
CREATE TABLE IF NOT EXISTS runs ({_COLUMNS}, live INTEGER);
CREATE TABLE IF NOT EXISTS issues ({_COLUMNS}, mark TEXT, attention INTEGER, ai TEXT,
    latest TEXT, hasScreenshot INTEGER);
CREATE INDEX IF NOT EXISTS runs_robot ON runs(robot);
CREATE INDEX IF NOT EXISTS issues_robot ON issues(robot);
CREATE INDEX IF NOT EXISTS runs_time ON runs(triggered DESC,id);
CREATE INDEX IF NOT EXISTS runs_failed ON runs(failed DESC,id);
CREATE INDEX IF NOT EXISTS issues_time ON issues(triggered DESC,id);
CREATE INDEX IF NOT EXISTS issues_failed ON issues(failed DESC,id);
"""


def _stamp(names):
    key = []
    for name in names:
        try:
            item = (storage.DATA_DIR / name).stat()
            key.append((item.st_ino, item.st_mtime_ns, item.st_size))
        except FileNotFoundError:
            key.append(None)
    return json.dumps(key)


def _refresh(db):
    # Index regeneration is one transaction. Never serve partial/old results
    # after a read error, including concurrent atomic file replacements.
    for _ in range(3):
        names = (_RUNS, "execution_history.json", _ANOMALIES, _RECYCLE, "settings.json", "screenshots")
        before = _stamp(names)
        try:
            cached = dict(db.execute("SELECT kind,stamp FROM generation"))
            path = storage.DATA_DIR / "settings.json"
            settings = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
            loops = set(normalize_loop_task_names(settings.get("loop_task_names")))
            # Pausing or changing an unrelated option never invalidates job history.
            rule_version = hashlib.sha256(json.dumps(sorted(loops)).encode()).hexdigest()
            with db:
                for table, files, source, count in (
                    ("runs", names[:2], lambda loops: _run_values(loops, db), 13),
                    ("issues", names[2:4] + ("screenshots",), _issue_values, 17),
                ):
                    version = "summary-v2:" + rule_version + _stamp(files)
                    if cached.get(table) == version:
                        continue
                    db.execute("DELETE FROM " + table)
                    db.executemany(f"INSERT INTO {table} VALUES ({','.join(['?'] * count)})", source(loops))
                    if table == "runs":
                        db.execute("DELETE FROM failure_notes WHERE id NOT IN (SELECT id FROM runs WHERE live=1)")
                    db.execute("INSERT OR REPLACE INTO generation VALUES (?,?)", (table, version))
                if before == _stamp(names):
                    return
                db.rollback()
        except (ValueError, sqlite3.IntegrityError, KeyError, TypeError, AttributeError):
            if before == _stamp(names):
                raise ValueError(_BAD_DATA) from None
    raise ValueError("数据正在更新，请稍后刷新。")


# Prefer the original snapshot on the anomaly page and the latest execution
# on the run page. A handled row stays visible until specifically recycled.
def _select(issues):
    src = "i" if issues else "r"
    return f"""
    SELECT {src}.id id, {src}.triggered time, coalesce(nullif(i.failed,0),r.failed,0) failureTime,
      {src}.name name, coalesce(nullif({src}.robot,''),r.robot,i.robot,'') robot,
      {src}.duration duration, {src}.advanced advanced, {src}.streak streak, {src}.loop loop,
      coalesce(nullif(i.summary,''),r.summary,'') summary, coalesce(i.ai,'') ai,
      coalesce(i.revision,r.revision) revision, coalesce(i.mark,'待处理') mark,
      coalesce(i.attention,0) attention, coalesce(i.hasScreenshot,0) hasScreenshot,
      coalesce(r.live,0) live, i.id IS NOT NULL hasIssue,
      coalesce(r.state,i.state) currentState,
      coalesce(nullif(i.latest,''),r.state,i.state) observed
    FROM {"issues i LEFT JOIN runs r" if issues else "runs r LEFT JOIN issues i"} ON r.id=i.id
    """


def _projection(view, by_failure):
    active = view == "runs" and not by_failure
    if view == "overview" or (view == "runs" and by_failure):
        base = _select(False) + " UNION ALL " + _select(True) + " WHERE r.id IS NULL"
    elif active:
        base = _select(False) + " WHERE r.live=1"
    else:
        base = _select(True)
    state = "currentState" if active else "CASE WHEN failureTime OR hasIssue THEN '异常' ELSE currentState END"
    return f"""WITH base AS ({base}), projected AS (
        SELECT *, {state} AS state,
          (failureTime>0 AND (currentState='完成' OR observed='完成')) AS recovered,
          (hasIssue AND mark='待处理' AND currentState!='完成'
           AND observed IN ('运行中','等待调度','停止中')) AS retrying
        FROM base
    ) """


def _row(item, *, brief=False):
    row = dict(item)
    for key in ("loop", "advanced", "attention", "retrying", "hasScreenshot", "recovered", "live", "hasIssue"):
        row[key] = bool(row[key])
    observed = row.pop("observed")
    row["retryState"] = observed if row["retrying"] else ""
    if brief and row["state"] != "异常":
        for key in ("summary", "ai", "revision", "currentState", "hasScreenshot", "retryState"):
            row.pop(key)
    return row


def _integer(body, name, default, lower, upper):
    value = body.get(name, default)
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError("分页或时段参数超出范围。")
    return value


def _query(db, body, overview):
    view = "overview" if overview else body.get("view", "attention")
    if not overview and view not in ("attention", "errors", "runs", "recycle"):
        raise ValueError("未知列表。")
    by_failure = bool(body.get("byFailure")) or body.get("slot") is not None
    sql = _projection(view, by_failure)
    key = "failureTime" if by_failure else "time"
    predicates, args = [], []
    for flag, condition in (("excludeLoop", "loop=0"), ("excludeAdvanced", "advanced=0"),
                            ("advanced", "advanced=1")):
        if body.get(flag):
            predicates.append(condition)
    if overview:
        midnight = datetime.combine(date.today(), datetime.min.time())
        start = int((midnight - timedelta(days=6)).timestamp() * 1000)
        stop = int((midnight + timedelta(days=1)).timestamp() * 1000)
        predicates.append("((time>=? AND time<?) OR (failureTime>=? AND failureTime<?))")
        args += [start, stop, start, stop]
    else:
        if view == "attention":
            predicates.append("attention=1")
        if view in ("attention", "errors"):
            predicates.append("mark!='回收站'")
        if view == "recycle":
            predicates.append("mark='回收站'")
        if by_failure:
            predicates.append("failureTime>0")
        if body.get("date"):
            try:
                day = date.fromisoformat(body["date"])
                begin = datetime.combine(day, datetime.min.time())
                end = begin + timedelta(days=1)
                if body.get("slot") is not None:
                    begin += timedelta(minutes=30 * _integer(body, "slot", 0, 0, 47))
                    end = begin + timedelta(minutes=30)
                args += [int(begin.timestamp() * 1000), int(end.timestamp() * 1000)]
            except (TypeError, ValueError, OverflowError, OSError):
                raise ValueError("日期或时段无效。") from None
            predicates.append(f"{key}>=? AND {key}<?")
        elif body.get("slot") is not None:
            raise ValueError("选择半小时时段时请同时提供日期。")
        for field in ("robot", "state", "mark", "id"):
            if not body.get(field):
                continue
            if field in ("state", "mark") and body[field] == "重试中":
                predicates.append("retrying=1")
            else:
                predicates.append(field + "=?")
                args.append(body[field])
        if body.get("q"):
            predicates.append("instr(lower(name||' '||robot||' '||id||' '||summary),lower(?))>0")
            args.append(body["q"].strip())
    clause = " FROM projected" + (" WHERE " + " AND ".join(predicates) if predicates else "")
    listing = sql + "SELECT *" + clause + f" ORDER BY {key} DESC,id"
    if overview:
        rows = [_row(item, brief=True) for item in db.execute(listing, args)]
        current = int(midnight.timestamp() * 1000)
        pending = [r for r in rows if r["time"] >= current and r["attention"] and r["mark"] == "待处理"]
        return {"rows": rows, "pending": sum(not r["retrying"] for r in pending),
                "retries": [r for r in rows if r["retrying"] and r["time"] >= current]}
    offset = _integer(body, "offset", 0, 0, 2_147_483_647)
    limit = _integer(body, "limit", 50, 1, 200)
    total = db.execute(sql + "SELECT count(*)" + clause, args).fetchone()[0]
    rows = [_row(item) for item in db.execute(listing + " LIMIT ? OFFSET ?", [*args, limit, offset])]
    robots = [r[0] for r in db.execute("SELECT robot FROM runs WHERE robot!='' UNION "
                                       "SELECT robot FROM issues WHERE robot!='' ORDER BY robot")]
    return {"rows": rows, "robots": robots, "offset": offset, "limit": limit, "total": total,
            "hasMore": offset + len(rows) < total}


class WebRecords:
    def __init__(self):
        self._gate = threading.Lock()

    def handle(self, route, body):
        if route not in ("records", "overview", "mark", "screenshot") or not isinstance(body, dict):
            raise ValueError("不支持的记录请求。")
        for key in ("q", "robot", "state", "mark", "id", "revision", "date"):
            if key in body and (not isinstance(body[key], str) or len(body[key]) > 500):
                raise ValueError("查询条件无效。")
        for key in ("advanced", "excludeLoop", "excludeAdvanced", "byFailure"):
            if key in body and type(body[key]) is not bool:
                raise ValueError("筛选项无效。")
        try:
            if route in ("mark", "screenshot"):
                if not body.get("id"):
                    raise ValueError("缺少执行标识。")
                return _mark(body) if route == "mark" else _image(body["id"])
            with self._gate, closing(sqlite3.connect(storage.DATA_DIR / "web_records.sqlite3")) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.executescript(_SCHEMA)
                db.row_factory = sqlite3.Row
                _refresh(db)
                db.execute("BEGIN")
                return _query(db, body, route == "overview")
        except (json.JSONDecodeError, UnicodeError, TypeError, KeyError, AttributeError):
            raise ValueError(_BAD_DATA) from None
        except (OSError, sqlite3.Error, RuntimeError):
            raise ValueError("本地记录读取或保存失败，请检查文件权限和空间并刷新。") from None
