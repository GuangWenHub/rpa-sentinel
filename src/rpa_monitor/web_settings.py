"""Allowlisted, local-only console routes. No credential value leaves this module."""

from __future__ import annotations

from datetime import date, datetime, timezone, timedelta
import hashlib
import hmac
import json
import re
import secrets
import threading

from . import ai_backend, codex_ai, config, rules, statistics, storage
from .web_records import iter_executions
from .web_connection import connection_mode, plugin_version

_PAGES = ("运行看板", "异常管理", "执行记录", "运行统计", "计划超时建议", "巡检设置", "系统监控", "机器人状态")
_LIMITS = {
    "frequency_minutes": 1440, "recovery_batch_size": 1000, "loop_error_threshold": 1000,
    "max_auto_retries": 3, "retry_timeout_minutes": 1440,
}
_FLAGS = {"read_roster", "ai_auto_retry", "block_if_same_task_running", "block_high_risk_keywords",
          "block_if_evidence_insufficient", "require_recent_success"}
_LISTS = {"loop_task_names", "retry_blacklist", "retry_block_keywords"}
_FIELDS = _FLAGS | _LISTS | set(_LIMITS) | {
    "start_time", "end_time", "ai_backend", "ai_api_base_url", "ai_api_model", "codex_model", "web_start_page", "yingdao_connection",
}
_SIGNER = secrets.token_bytes(32)
_ORIGIN = "https://api.yingdao.com"
_ID = "YINGDAO_ACCESS_KEY_ID"
_SECRET = "YINGDAO_ACCESS_KEY_SECRET"


def _names(value):
    if not isinstance(value, list) or len(value) > 5000:
        raise ValueError("任务或关键词列表格式无效")
    if any(not isinstance(s, str) or len(s) > 1024 or len(s.splitlines()) > 1 or "\x00" in s for s in value):
        raise ValueError("请检查任务名称或关键词，每行只填写一项")
    return list(dict.fromkeys(s.strip() for s in value if s.strip()))


def _validate(values):
    if not isinstance(values, dict) or set(values) != _FIELDS:
        raise ValueError("设置字段有变化，请重新加载")
    connection_mode(values)
    if values["web_start_page"] not in _PAGES or values["ai_backend"] not in ("cli", "api"):
        raise ValueError("启动页或 AI 后端无效")
    if any(type(values[k]) is not bool for k in _FLAGS):
        raise ValueError("开关值无效")
    for field, limit in _LIMITS.items():
        if type(values[field]) is not int or not 1 <= values[field] <= limit:
            raise ValueError(f"请输入 1 至 {limit} 之间的整数")
    for field in ("start_time", "end_time"):
        if not isinstance(values[field], str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", values[field]):
            raise ValueError("请填写完整的巡检起止时间")
    if values["start_time"] >= values["end_time"]:
        raise ValueError("结束时间须晚于开始时间，暂不支持跨日")
    if values["ai_backend"] == "api":
        ai_backend.api_settings(values["ai_api_base_url"], values["ai_api_model"])
    else:
        config.validate_codex_model(values["codex_model"])
    return {**values, **{field: _names(values[field]) for field in _LISTS}}


def load_saved_settings():
    path = config.SETTINGS_FILE
    if path.exists():
        try:
            if not isinstance(json.loads(path.read_text(encoding="utf-8-sig")), dict):
                raise ValueError()
        except ValueError:
            raise ValueError("原设置文件异常，请检查后再保存") from None
    data = config.load_settings()
    data.setdefault("web_start_page", _PAGES[0])
    connection_mode(data)
    for field in _LISTS:
        _names(data[field])
    if any(type(data[k]) is not bool for k in _FLAGS) or any(
            type(data[k]) is not int for k in _LIMITS) or any(
            not isinstance(data[k], str) for k in ("start_time", "end_time", "web_start_page", "ai_backend")):
        raise ValueError("原设置字段类型异常，请检查本机设置后重新加载")
    if type(data.get("paused", False)) is not bool:
        raise ValueError("暂停状态格式无效")
    config.validate_codex_model(data["codex_model"])
    return data


def _revision():
    # Keyed digests prevent the session revision becoming an offline secret verifier.
    digest = hmac.new(_SIGNER, digestmod=hashlib.sha256)
    for path in (config.SETTINGS_FILE, config.ENV_FILE):
        if path.exists():
            digest.update(str(path.stat().st_mtime_ns).encode())
            digest.update(path.read_bytes())
        digest.update(b"\x00")
    return digest.hexdigest()


def _replace_keys(pair, revision):
    if not isinstance(pair, dict) or set(pair) != {"id", "secret"}:
        raise ValueError("请同时填写 Access Key ID 和 Secret")
    if any(not isinstance(v, str) or not re.fullmatch(r"""[^\s'"#\x00-\x1f\x7f]{1,2048}""", v) or not v.isascii()
           for v in pair.values()):
        raise ValueError("影刀凭据无效，请检查空白或特殊字符")
    if config.env("YINGDAO_API_BASE_URL", _ORIGIN).rstrip("/") != _ORIGIN:
        raise ValueError("仅支持影刀公有云，请先核对本机 .env 的服务地址")
    path = config.ENV_FILE
    old = path.read_bytes().decode("utf-8") if path.exists() else ""
    bom = old.startswith("\ufeff")
    text = old.removeprefix("\ufeff")
    newline = "\r\n" if "\r\n" in text else "\n"
    for name, value in ((_ID, pair["id"]), (_SECRET, pair["secret"])):
        pattern = re.compile(r"(?m)^([ \t]*" + name + r"[ \t]*=[ \t]*)[^\r\n]*")
        matches = list(pattern.finditer(text))
        if len(matches) > 1:
            raise ValueError("存在重复的影刀配置项，请先检查 .env")
        if matches:
            text = pattern.sub(lambda m: m.group(1) + value, text)
        else:
            if text and not text.endswith("\n"):
                text += newline
            text += name + "=" + value + newline
    if _revision() != revision:
        raise ValueError("本机配置已更新，请刷新后重试")
    storage._atomic_write_text(path, ("\ufeff" if bom else "") + text)


def _version(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class WebSettings:
    """Use the existing config, AI and statistics modules as the sources of truth."""

    def __init__(self):
        self.detect_plugin = None
        self._reports = threading.Lock()
        self._init = threading.Lock()
        self._catalog = None
        self._tasks = []
        self._catalog_lock = threading.Lock()

    def _task_names(self):
        path = config.DATA_DIR / "run_records.json"
        with self._catalog_lock:
            stamp = None
            if path.exists():
                meta = path.stat()
                stamp = (meta.st_ino, meta.st_mtime_ns, meta.st_size)
            if stamp != self._catalog:
                self._tasks = sorted({rules.task_name(job) for job in iter_executions()})
                self._catalog = stamp
            return self._tasks

    def _snapshot(self):
        with storage.anomaly_transaction():
            before = _revision()
            settings = load_saved_settings()
            env = config.read_dotenv()
            if before != _revision():
                raise ValueError("配置正在保存，请重新加载")
        warnings = []
        try:
            names = self._task_names()
        except (OSError, ValueError):
            names = []
            warnings.append("本地运行记录暂不可用，仅显示手动保存的名单。")
        if settings["ai_api_base_url"] != "" or settings["ai_api_model"] != "":
            try:
                ai_backend.api_settings(settings["ai_api_base_url"], settings.get("ai_api_model"))
            except ai_backend.AIUnavailable:
                settings["ai_api_base_url"] = settings["ai_api_model"] = ""
                warnings.append("已隐藏无效的 API 配置，请核对模型名和不含凭据的地址。")
        return {
            "revision": before, "warnings": warnings,
            "values": {k: settings[k] for k in _FIELDS},
            "models": settings["codex_models"],
            "defaultWords": config.DEFAULT_SETTINGS["retry_block_keywords"],
            "names": names,
            "autoLoops": [name for name in names if rules.is_loop_task(name)],
            "shadowReady": bool(env.get(_ID) and env.get(_SECRET)),
            "publicCloud": env.get("YINGDAO_API_BASE_URL", _ORIGIN).rstrip("/") == _ORIGIN,
        }

    def _save(self, body):
        with storage.anomaly_transaction():
            if body.get("revision") != _revision():
                raise ValueError("本机设置已变化，请重新加载后再保存")
            if set(body) == {"revision", "shadow"}:
                _replace_keys(body["shadow"], body["revision"])
            else:
                if set(body) - {"revision", "values", "key"} or not isinstance(body.get("key", ""), str):
                    raise ValueError("设置请求格式无效")
                values = _validate(body.get("values"))
                key = body.get("key", "")
                if key and (values["ai_backend"] != "api" or any(
                        key in s for value in values.values()
                        for s in (value if isinstance(value, list) else [value]) if isinstance(s, str))):
                    raise ValueError("API Key 只能填写在专用密钥框中")
                current = load_saved_settings()
                if values["ai_backend"] == "api" or values["codex_model"] == current["codex_model"]:
                    current.pop("codex_model", None)
                    values.pop("codex_model")
                if _revision() != body["revision"]:
                    raise ValueError("本机配置已更新，请重新加载")
                config.save_settings({**current, **values}, api_key=key if values["ai_backend"] == "api" else None)
        return self._snapshot()

    def _stats(self, body):
        today = datetime.now(timezone(timedelta(hours=8))).date()
        try:
            start = date.fromisoformat(body.get("start", today.replace(day=1).isoformat()))
            end = date.fromisoformat(body.get("end", today.isoformat()))
        except (TypeError, ValueError):
            raise ValueError("请选择完整的日期范围") from None
        if not 2000 <= start.year <= end.year <= 2100 or not 0 <= (end - start).days <= 3660:
            raise ValueError("日期范围无效，单次最多查询 3661 天")
        selected = _names(body.get("selected", []))
        with self._reports:
            result = statistics.report(start.isoformat(), end.isoformat(), selected, with_samples=True)
        safe = {k: result[k] for k in (
            "summary", "today", "start", "end", "trends", "availableRpas", "rules",
            "excludedLoops", "excludedAdvanced", "incompleteChainRecords", "invalidDates",
            "coverageStart", "coverageEnd", "selectedRpas",
        )}
        safe["revision"] = _version(result["rules"])
        safe["detailId"] = result.get("detailId", "")
        for field in ("rankings", "failureDetails"):
            safe[field] = {}
            for order, rows in result[field].items():
                safe[field][order] = [
                    {k: v for k, v in r.items() if k not in ("aliases", "scheduleUuid", "identityBasis")}
                    for r in (rows[:20] if field == "rankings" else rows)
                ]
        return safe

    def handle(self, route, body):
        if not isinstance(body, dict):
            raise ValueError("请求格式无效")
        try:
            if route == "init-ai":
                if set(body) != {"confirmed"} or body["confirmed"] is not True:
                    raise ValueError("请先确认初始化本地分析会话")
                if not self._init.acquire(blocking=False):
                    raise ValueError("正在初始化本地分析会话")
                try:
                    if load_saved_settings()["ai_backend"] != "cli":
                        raise ValueError("仅本地 CLI 模式可初始化会话")
                    try:
                        result = codex_ai.initialize_analysis_session()
                    except ai_backend.AIUnavailable:
                        # The CLI diagnostic may contain its command output.
                        raise ValueError("初始化未完成，请检查本机 Codex CLI、登录状态、模型和额度。") from None
                    if result.get("ok") is not True or result.get("schemaValidated") is not True:
                        raise ValueError("初始化未通过验证，请检查本地 Codex 模型。")
                    return {"message": "已初始化本机 Codex 分析会话，后续分析将使用新会话。"}
                finally:
                    self._init.release()
            if route == "plugin-version":
                if body:
                    raise ValueError("插件检测不接受自定义参数")
                return (self.detect_plugin or plugin_version)()
            if route == "settings":
                return self._snapshot()
            if route == "save-settings":
                return self._save(body)
            if route == "test-ai":
                if set(body) - {"base", "model", "key"} or type(body.get("key", "")) is not str:
                    raise ValueError("连接测试参数无效")
                base, model = ai_backend.api_settings(body.get("base"), body.get("model"))
                key = body.get("key", "")
                if key and (key in base or key in model):
                    raise ValueError("请将 API Key 仅填在密钥输入框")
                return ai_backend.test_connection(base, model, key)
            if route == "stats":
                return self._stats(body)
            if route == "stats-rules":
                with storage.anomaly_transaction():
                    current = statistics.load_rules()
                    if not body:
                        return {"revision": _version(current), "rules": current}
                    if body.get("revision") != _version(current):
                        raise ValueError("统计口径已变化，请刷新后重试")
                    values = body.get("rules")
                    if not isinstance(values, dict) or set(values) != set(statistics.DEFAULTS):
                        raise ValueError("统计口径不完整")
                    saved = statistics.save_rules(values)
                    return {"revision": _version(saved), "rules": saved}
            if route == "clear-stats":
                if not body:
                    return statistics.clear_cache()
                if set(body) != {"version", "confirm"} or body["confirm"] is not True or not body["version"]:
                    raise ValueError("请先预览并确认清理统计缓存")
                return statistics.clear_cache(body["version"])
        except ai_backend.AIUnavailable as error:
            raise ValueError(str(error)) from None
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise ValueError("本机文件读写异常，请检查配置后重试") from None
        raise ValueError("未知设置操作")
