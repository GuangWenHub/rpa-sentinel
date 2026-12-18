"""Previewed, read-back-verified plan timeout updates and conditional undo."""

from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
from uuid import uuid4

from .config import DATA_DIR
from .plan_timeout import LoginExpired, ProjectedPlan, duration, minutes, update_payload, validate_plan
from .storage import operation_lock, write_json

LEDGER = "plan_timeout_batches.json"
WAIT = ("enabledWaitTimeout", "waitTimeoutSettings", "waitTimeout")
RUN = ("enableRunTimeout", "runTimeoutSettings", "runTimeout")


@dataclass(frozen=True)
class Target:
    plan_id: str
    app_id: str = ""
    slot_id: str = ""


@dataclass(frozen=True)
class Value:
    enabled: bool
    minutes: int
    settings_present: bool = True
    parts: tuple | None = None

    def label(self):
        return f"{self.minutes} 分钟" if self.enabled else "无（不限制）"


@dataclass(frozen=True)
class Change:
    target: Target
    plan_name: str
    field_name: str
    before: Value
    after: Value
    source: str
    config_hash: str = ""
    expected_enabled: bool | None = None


def slot_targets(plan):
    """A repeated app ID needs a distinct server-provided slot identity."""
    robots = plan.get("robots")
    if not isinstance(robots, list) or any(not isinstance(r, dict) for r in robots):
        raise ValueError("计划应用配置无法识别")
    app_ids = [r.get("robotUuid") for r in robots]
    slot_ids = [r.get("slotUuid") or r.get("uuid") for r in robots]
    for app, slot in zip(app_ids, slot_ids):
        if not isinstance(app, str) or not app:
            yield None
        elif isinstance(slot, str) and slot and slot_ids.count(slot) == 1:
            yield Target(plan["scheduleUuid"], app, slot)
        elif app_ids.count(app) == 1:
            yield Target(plan["scheduleUuid"], app)
        else:
            yield None


def _location(plan, target):
    if target.plan_id != plan.get("scheduleUuid"):
        raise ValueError("计划身份已变更")
    if not target.app_id:
        return plan, WAIT
    targets = list(slot_targets(plan))
    if target not in targets:
        raise ValueError("应用槽位身份已变更或无法确认")
    return plan["robots"][targets.index(target)], RUN


def read_value(plan, target):
    row, (flag, settings, prefix) = _location(plan, target)
    value = row.get(settings)
    if type(row.get(flag)) is not bool or (value is not None and not isinstance(value, dict)):
        raise ValueError("当前超时配置无法核对")
    value = value or {}
    allowed = {prefix + key for key in ("Day", "Hour", "Min")}
    if any(k not in allowed | {prefix} or (v is not None and (type(v) is not int or v < 0))
           for k, v in value.items()):
        raise ValueError("当前超时字段格式无法核对")
    total = minutes(value, prefix)
    if row[flag]:
        duration(total)
    parts = tuple(sorted((key, value[key]) for key in allowed if key in value)) if isinstance(row.get(settings), dict) else None
    return Value(row[flag], total, settings in row, parts)


def desired_value(current, target, text):
    if text in ("无", "无（不限制等待）") and not target.app_id:
        return Value(False, current.minutes, current.settings_present, current.parts)
    if not text.isascii() or not text.isdecimal() or len(text) > 5:
        raise ValueError("请输入整分钟，等待时间也可选择「无」")
    total = int(text)
    d, h, m = duration(total)
    if current.enabled and current.minutes == total:
        return current
    prefix = RUN[2] if target.app_id else WAIT[2]
    return Value(True, total, True, tuple(sorted(zip(
        (prefix + key for key in ("Day", "Hour", "Min")), (d, h, m)))))


def _set(plan, target, value):
    row, (flag, settings, prefix) = _location(plan, target)
    row[flag] = value.enabled
    if not value.settings_present:
        row.pop(settings, None)
    else:
        # Disabling waiting retains the server's existing settings verbatim.
        existing = row.get(settings)
        existing_parts = tuple(sorted((k, v) for k, v in existing.items()
                                      if k != prefix)) if isinstance(existing, dict) else None
        if existing_parts != value.parts or settings not in row:
            row[settings] = None if value.parts is None else dict(value.parts)


def config_hash(plan):
    if isinstance(plan, ProjectedPlan):
        return plan.critical
    critical = {key: plan[key] for key in ("type", "clientScope", "robotClientUuids",
                 "robotClientGroup", "executeScope") if key in plan}
    critical["robots"] = [{key: value for key, value in row.items()
                           if key not in {*RUN[:2], "name", "robotName", "remark"}}
                          for row in plan["robots"]]
    encoded = json.dumps(critical, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _projection(plan):
    payload = update_payload(plan)
    for key in ("cronInterface", "stopCronInterface"):
        if isinstance(payload.get(key), dict):
            payload[key].pop("nextTime", None)
    for row, (flag, settings, prefix) in ((payload, WAIT), *((robot, RUN) for robot in payload["robots"])):
        if isinstance(row.get(settings), dict):
            row[settings] = {**{k: v for k, v in row[settings].items()
                               if k not in {prefix, prefix + "Day", prefix + "Hour", prefix + "Min"}},
                             prefix: minutes(row[settings], prefix)}
    return payload


def read_ledger():
    try:
        with (DATA_DIR / LEDGER).open(encoding="utf-8-sig") as stream:
            value = json.load(stream)
    except FileNotFoundError:
        return []
    if not isinstance(value, list) or any(not isinstance(batch, dict) or
            not isinstance(batch.get("plans"), list) for batch in value):
        raise ValueError("本地批次账本无法读取，已停止写入")
    return value


def undo_changes(batch, *, later=()):
    """Only the most recent confirmed write to a field is eligible for rollback."""
    if batch.get("undo"):
        return []
    blocked = {Target(**row["target"]) for other in later for plan in other["plans"]
               if plan["status"] in ("已确认", "结果待核实") for row in plan["fields"]}
    changes = []
    for plan in batch["plans"]:
        if plan["status"] != "已确认":
            continue
        for row in plan["fields"]:
            if Target(**row["target"]) in blocked:
                continue
            def restore_value(data):
                return Value(**{**data, "parts": tuple(map(tuple, data["parts"]))
                                if data["parts"] is not None else None})
            changes.append(Change(Target(**row["target"]), row["plan_name"], row["field_name"],
                                  restore_value(row["after"]), restore_value(row["before"]), "撤回"))
    return changes


def check_undo(session, changes, before_read):
    """Check currently eligible fields for the preview; submit will check again."""
    kept, skipped = [], []
    plans = {}
    for change in changes:
        uid = change.target.plan_id
        if uid not in plans:
            before_read()
            try:
                plans[uid] = session.read(uid)
            except LoginExpired:
                raise
            except (RuntimeError, ValueError):
                plans[uid] = None
        try:
            current = plans[uid]
            if current is None:
                raise ValueError("无法读取现行配置")
            validate_plan(current)
            value = read_value(current, change.target)
            if (value.enabled, value.minutes) != (change.before.enabled, change.before.minutes):
                raise ValueError(f"已变更为 {value.label()}")
        except ValueError as exc:
            skipped.append(f"{change.plan_name} · {change.field_name}：{exc}")
        else:
            kept.append(change)
    return kept, skipped


def execute_batch(session, changes, *, undo="", stop=None, report=lambda _: None):
    """Never retry an uncertain request. Journal intent before every submission."""
    groups = {}
    for change in changes:
        groups.setdefault(change.target.plan_id, []).append(change)
    batch = {"id": uuid4().hex, "at": datetime.now().astimezone().isoformat(),
             "undo": undo, "plans": []}
    expired = False
    batch["plans"] = [
        {"plan_id": plan_id, "name": items[0].plan_name, "fields": [],
         "skipped": [], "status": "未执行", "message": ""}
        for plan_id, items in groups.items()
    ]
    with operation_lock("plan_timeout_batches") as acquired:
        if not acquired:
            raise RuntimeError("另一批计划正在写入，请等待其完成")
        ledger = read_ledger()
        if undo:
            matching = [i for i, original in enumerate(ledger) if original["id"] == undo]
            if len(matching) != 1:
                raise ValueError("找不到唯一的原写入批次，已停止撤回")
            index = matching[0]
            eligible = set(undo_changes(ledger[index], later=ledger[index + 1:]))
        ledger.append(batch)
        write_json(LEDGER, ledger)
        for result in batch["plans"]:
            plan_id = result["plan_id"]
            items = groups[plan_id]
            try:
                if expired:
                    result["message"] = "登录过期，本计划未执行"
                    continue
                if stop is not None and stop.is_set():
                    result["message"] = "程序正在退出，本计划未执行"
                    continue
                if undo:
                    for item in items:
                        if item not in eligible:
                            result["skipped"].append(f"{item.field_name}：已被后续批次处理或不符合撤回条件")
                    items = [item for item in items if item in eligible]
                    if not items:
                        result["status"] = "无可写变更"
                        continue
                current = session.read(plan_id)
                validate_plan(current)
                proposed = deepcopy(current)
                if len({c.target for c in items}) != len(items):
                    raise ValueError("预览包含重复字段")
                if any(row.expected_enabled is not None and row.expected_enabled is not current["enabled"] for row in items):
                    raise ValueError("计划启停状态已变更，请刷新后重新预览")
                for change in items:
                    try:
                        latest = read_value(current, change.target)
                        if (latest.enabled, latest.minutes) != (change.before.enabled, change.before.minutes):
                            raise ValueError(f"最新值 {latest.label()}，预览值 {change.before.label()}")
                        if change.config_hash and config_hash(current) != change.config_hash:
                            raise ValueError("机器范围、应用槽位或参数已变更，请重新生成")
                    except ValueError as exc:
                        result["skipped"].append(f"{change.field_name}：{exc}")
                        if not undo:
                            result["status"] = "冲突跳过"
                        continue
                    if change.before != change.after:
                        _set(proposed, change.target, change.after)
                        result["fields"].append(asdict(change))
                if result["status"] == "冲突跳过":
                    continue
                if not result["fields"]:
                    result["status"] = "无可写变更"
                    continue
                if stop is not None and stop.is_set():
                    result["message"] = "程序正在退出，本计划未执行"
                    continue
                result["status"] = "结果待核实"
                result["message"] = "已记录写入意图，等待回读"
                write_json(LEDGER, ledger)
                try:
                    session.submit_update(proposed)
                except LoginExpired:
                    expired = True
                    result["message"] = "登录已失效，重新连接后先回读核实"
                    continue
                except (RuntimeError, OSError):
                    result["message"] = "响应不明确，已进行单次回读"
                checked = session.read(plan_id)
                if _projection(checked) != _projection(proposed):
                    result["message"] = "回读配置有差异，请到影刀核实"
                    continue
                result["status"], result["message"] = "已确认", "目标值及其余写入字段回读一致"
            except LoginExpired:
                expired = True
                result["message"] = "影刀登录已失效，请重新连接"
            except ValueError as exc:
                if result["status"] != "结果待核实":
                    result["status"] = "冲突跳过"
                    result["message"] = str(exc)
                else:
                    result["message"] = "回读结构无法核实"
            except (RuntimeError, OSError):
                result["message"] = "影刀连接或回读失败，请核对当前状态"
            finally:
                write_json(LEDGER, ledger)
                report(result)
    return batch, expired
