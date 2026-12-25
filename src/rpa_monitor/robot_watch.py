"""Opt-in robot monitoring for the local Windows helper. No polling at import time."""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta, timezone

from . import config, storage
from .yingdao import OpenAPIError, YingdaoClient

FILE = "robot_watch.json"
GLOBAL = ("enabled", "windows", "urgent")
FLAGS = ("watch", "down", "up", "evening")
BEIJING = timezone(timedelta(hours=8))
CLIENTS = "/oapi/dispatch/v2/client/list"
ONLINE = {"idle": True, "running": True, "offline": False}  # Only values confirmed for this tenant.


def _now():
    return datetime.now(BEIJING)


def _stamp(at):
    return at.strftime("%Y-%m-%d %H:%M:%S")


def _slot(at):
    if (at.hour == 17 and at.minute % 10 == 0) or (at.hour == 18 and at.minute == 0):
        return _stamp(at)[:16]
    return ""


def _credential_stamp():
    try:
        return config.ENV_FILE.stat().st_mtime_ns
    except FileNotFoundError:
        return 0


def _read_clients(client):
    rows = {}
    expected = None
    for number in range(1, 101):
        response = client._post(CLIENTS, {"page": number, "size": 100})
        page, data = response.get("page"), response.get("data")
        if not isinstance(page, dict) or not isinstance(data, list):
            raise ValueError("不完整的机器人列表")
        total, size, pages = page.get("total"), page.get("size"), page.get("pages")
        if (any(type(v) is not int for v in (total, size, pages, page.get("page")))
                or not 1 <= size <= 100 or not 0 <= total <= 100 * size
                or pages != (total + size - 1) // size and not (total == 0 and pages == 1)
                or page["page"] != number or len(data) != min(size, total - len(rows))
                or expected is not None and expected != (total, size)):
            raise ValueError("机器人分页不完整")
        expected = total, size
        for item in data:
            uid = item.get("robotClientUuid")
            name = item.get("robotClientName")
            if (not isinstance(uid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", uid)
                    or uid in rows or not isinstance(name, str) or not name.strip()
                    or len(name) > 200 or not name.isprintable()):
                raise ValueError("机器人身份不明")
            status = item.get("status")
            if not isinstance(status, str) or status not in ONLINE:
                status = "unknown"
            rows[uid] = {"id": uid, "name": name, "status": status, "online": ONLINE.get(status)}
        if len(rows) == total:
            return rows
    raise ValueError("机器人列表超过分页上限")


def _empty():
    return {**dict.fromkeys(GLOBAL, False), "robots": [], "events": [], "updatedAt": "",
            "error": "", "seen": {}, "slot": "", "revision": 0}


def _load():
    try:
        saved = json.loads((storage.DATA_DIR / FILE).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return _empty()
    if (not isinstance(saved, dict) or not isinstance(saved.get("robots"), list)
            or any(type(saved.get(k)) is not bool for k in GLOBAL)
            or not isinstance(saved.get("seen"), dict) or not isinstance(saved.get("slot"), str)
            or not isinstance(saved.get("events"), list) or type(saved.get("revision")) is not int
            or saved["revision"] < 0 or not isinstance(saved.get("error"), str)
            or not isinstance(saved.get("updatedAt"), str)):
        raise ValueError("机器人监控设置不可用")
    ids = set()
    for row in saved["robots"]:
        if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", row["id"]) or row["id"] in ids
                or not isinstance(row.get("name"), str) or not row["name"].strip()
                or not isinstance(row.get("status"), str) or "online" not in row
                or (row["online"] is not None and type(row["online"]) is not bool)
                or any(type(row.get(k)) is not bool for k in FLAGS)):
            raise ValueError("机器人偏好不可用")
        ids.add(row["id"])
    # Never use a damaged transition baseline or deduplication slot to trigger a message.
    if (any(uid not in ids or type(flag) is not bool for uid, flag in saved["seen"].items())
            or (saved["slot"] and _slot(datetime.fromisoformat(saved["slot"])) != saved["slot"])
            or any(not isinstance(event, dict) or not isinstance(event.get("time"), str)
                   or not isinstance(event.get("message"), str) for event in saved["events"])):
        raise ValueError("机器人监控历史不可用")
    return saved


def _save(state):
    storage.write_json(FILE, state, initialize=False)


def _event(state, at, message):
    state["events"] = [{"time": _stamp(at), "message": message}, *state["events"][:49]]


def _public(state):
    return {k: state[k] for k in (*GLOBAL, "robots", "events", "error", "updatedAt", "revision")}


def _set_flags(target, fields, updates):
    for key in fields:
        if key in updates:
            if type(updates[key]) is not bool:
                raise ValueError("监控开关必须为布尔值")
            target[key] = updates[key]


def _merge(state, clients, at, dispatch):
    """Record a complete observation. Unknown and missing identities break continuity."""
    previous = {r["id"]: r for r in state["robots"]}
    missing = [dict(old, online=None, status="missing") for uid, old in previous.items()
               if uid not in clients and any(old[k] for k in FLAGS)]
    rows = []
    seen = state["seen"]
    changes, offline = [], []
    for uid, observation in clients.items():
        old = previous.get(uid, {})
        row = {**observation, **{k: old.get(k, False) for k in FLAGS}}
        rows.append(row)
        online = row["online"]
        if online is None:
            seen.pop(uid, None)
            continue
        if dispatch:
            if (uid in seen and online != seen[uid] and row["watch"]
                    and row["up" if online else "down"]):
                changes.append(row["name"] + (" 已上线" if online else " 已掉线"))
            seen[uid] = online
            if row["evening"] and not online:
                offline.append(row["name"])
    state["seen"] = {uid: v for uid, v in seen.items() if uid in clients}
    state["robots"] = rows + missing
    state["updatedAt"] = _stamp(at)
    state["error"] = ""
    return changes, offline


def _escalate(names):
    from .feishu_urgent import send_offline_urgent
    return send_offline_urgent(names, enabled=True)


def _channel_result(result):
    labels = {"accepted": "已受理", "failed": "失败", "skipped": "未发起", "duplicate": "已去重",
              "outside_window": "已过时段", "disabled": "未开启", "partial": "部分失败"}
    def label(value):
        return labels.get(value, "待核实")
    reasons = {"identity_unverified": "，请核对飞书身份与权限", "reservation_failed": "，去重记录不可用",
               "message_rejected": "，飞书拒绝私信", "window_closed": "，已过发送时段"}
    return ("飞书加急给本人" + label(result.get("status")) + "（电话" + label(result.get("phone"))
            + "，短信" + label(result.get("sms")) + "）" + reasons.get(result.get("reason"), ""))


class RobotWatch:
    """One shared instance per local helper. Network and notification I/O run outside file locks."""

    def __init__(self, notify=None):
        self._notify = notify
        self._client = None
        self._client_stamp = None
        self._auth_rejected_at = None
        self._fetch_lock = threading.Lock()
        self._fault = ""

    def snapshot(self, refresh: bool = False) -> dict:
        try:
            if refresh is True:
                self._poll(dispatch=False)
                self._fault = ""
            state = _load()
        except (OSError, ValueError, TypeError, KeyError):
            state = _empty()
            state["error"] = "机器人设置读取或保存失败，未覆盖原文件"
        if self._fault:
            state["error"] = self._fault
        return _public(state)

    def configure(self, settings: dict) -> dict:
        if not isinstance(settings, dict) or not isinstance(settings.get("robots", []), list):
            raise ValueError("机器人设置格式错误")
        with storage.anomaly_transaction():
            state = _load()
            if "revision" in settings and settings["revision"] != state["revision"]:
                raise ValueError("监测设置已由其他窗口修改，请刷新并重新确认")
            enabled = state["enabled"]
            _set_flags(state, GLOBAL, settings)
            stations = {r["id"]: r for r in state["robots"]}
            changed = set()
            for row in settings.get("robots", []):
                uid = row.get("id") if isinstance(row, dict) else None
                if not isinstance(uid, str) or uid not in stations or uid in changed:
                    raise ValueError("请重新获取机器人名单后再保存")
                changed.add(uid)
                previous = stations[uid]["watch"]
                _set_flags(stations[uid], FLAGS, row)
                if stations[uid]["watch"] != previous:
                    state["seen"].pop(uid, None)
            if enabled != state["enabled"]:
                state["seen"] = {}
            state["revision"] += 1
            _save(state)
            self._fault = ""
            return _public(state)

    def tick(self) -> None:
        try:
            self._poll(dispatch=True)
            self._fault = ""
        except (OSError, ValueError, TypeError, KeyError):
            self._fault = "机器人监控状态未能可靠保存，请检查本地文件和权限"

    def _poll(self, *, dispatch):
        with self._fetch_lock:
            initial = _load()
            if dispatch and not initial["enabled"]:
                return
            start = _now()
            evening_due = _slot(start) > initial["slot"] and any(row["evening"] for row in initial["robots"])
            if dispatch and not evening_due and not any(row["watch"] for row in initial["robots"]):
                return
            stamp = None
            try:
                stamp = _credential_stamp()
                # A rejected key must not suppress a user refresh, replacement
                # credentials or another chance in a still-unconfirmed evening slot.
                rejected = self._auth_rejected_at
                if (dispatch and not evening_due and rejected and stamp == self._client_stamp
                        and initial["error"] and timedelta(0) <= start - rejected < timedelta(minutes=5)):
                    return
                self._auth_rejected_at = None
                if self._client is None or self._client_stamp != stamp:
                    self._client = YingdaoClient()
                    self._client_stamp = stamp
                clients = _read_clients(self._client)
            except Exception as exc:
                self._client = None
                error = "机器人列表读取失败或分页不完整，本次不判断上下线"
                if isinstance(exc, OpenAPIError):
                    error = str(exc)
                    if exc.auth and exc.code == "400" and not exc.limited:
                        self._auth_rejected_at = start
                with storage.anomaly_transaction():
                    state = _load()
                    if stamp is not None and stamp != _credential_stamp():
                        return
                    if state["revision"] == initial["revision"]:
                        if state["error"] != error:
                            _event(state, _now(), error)
                        for row in state["robots"]:
                            row.update(online=None, status="unknown")
                        state.update(seen={}, error=error)
                        _save(state)
                return

            with storage.anomaly_transaction():
                state = _load()
                if state["revision"] != initial["revision"] or stamp != _credential_stamp():
                    return  # preferences or credentials changed during the request
                at = _now()
                changes, offline = _merge(state, clients, at, dispatch)
                slot = _slot(at)
                if dispatch and slot and slot == _slot(start) and slot > state["slot"]:
                    state["slot"] = slot
                    if offline:
                        changes.append(slot[-5:] + " 下班未上线 · " + "、".join(offline))
                else:
                    offline = []
                urgent = bool(offline and at.hour == 18 and state["urgent"])
                message = " · ".join(changes)
                if message:
                    _event(state, at, message)
                # Persist the slot and transition before attempting delivery, even on failure.
                _save(state)
            if message:
                self._deliver(state, at, message, offline if urgent else [])

    def _deliver(self, state, at, message, escalate):
        outcomes = []
        if escalate:
            if _slot(_now()) != _slot(at):
                outcomes.append("已过 18:00，未向本人发起飞书加急")
            else:
                try:
                    outcomes.append(_channel_result(_escalate(escalate)))
                except Exception:
                    outcomes.append("飞书电话和短信加急失败或结果待核实，未重发")
        if state["windows"]:
            try:
                if self._notify is None:
                    outcomes.append("Windows 通知未提交，未连接哨兵托盘")
                else:
                    self._notify("RPA 异常哨兵 · 机器人提醒", message)
                    outcomes.append("Windows 通知已提交")
            except TimeoutError:
                outcomes.append("Windows 托盘响应超时，通知结果待核实")
            except Exception:
                outcomes.append("Windows 通知提交失败，哨兵托盘不可用或系统未接受请求")
        if outcomes:
            with storage.anomaly_transaction():
                live = _load()
                result = "，".join(outcomes)
                for event in live["events"]:
                    if event["time"] == _stamp(at) and event["message"] == message:
                        event["message"] += " · " + result
                        break
                _save(live)
