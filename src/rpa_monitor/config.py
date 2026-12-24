from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
SRC_DIR = PACKAGE_DIR.parent
AUTOMATION_DIR = SRC_DIR.parent
PROJECT_DIR = AUTOMATION_DIR
DATA_DIR = AUTOMATION_DIR / "data"
SCREENSHOT_DIR = DATA_DIR / "screenshots"
ENV_FILE = AUTOMATION_DIR / ".env"
SETTINGS_FILE = DATA_DIR / "settings.json"

DEFAULT_SETTINGS = {
    "yingdao_connection": "fallback",
    "ai_backend": "cli", "ai_api_base_url": "", "ai_api_model": "",
    "loop_error_threshold": 5, "loop_task_names": [],
    "read_roster": True, "start_time": "08:00", "end_time": "17:30", "frequency_minutes": 10, "recovery_batch_size": 50,
    "ai_auto_retry": False, "max_auto_retries": 2, "block_if_same_task_running": True,
    "block_high_risk_keywords": True, "block_if_evidence_insufficient": True,
    "require_recent_success": True, "retry_timeout_minutes": 45,
    "retry_block_keywords": ["订单", "采购", "付款", "支付", "库存写入", "补货"],
    "retry_blacklist": [], "hidden_columns": [],
}


def ensure_layout() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True); SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    for name in ("anomalies.ndjson", "monitor_state.json", "monitor_status.json", "roster_cache.json", "run_records.json"):
        old, new = AUTOMATION_DIR / name, DATA_DIR / name
        if old.exists() and not new.exists(): shutil.copy2(old, new)


def read_dotenv() -> dict[str, str]:
    values: dict[str, str] = {}
    if not ENV_FILE.exists(): return values
    for raw in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line: continue
        key, value = line.split("=", 1); value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'": value = value[1:-1]
        values[key.strip()] = value
    return values


def env(name: str, default: str = "") -> str: return read_dotenv().get(name, default)


def recovery_batch_size(value=50) -> int:
    try:
        if isinstance(value, bool): return 50
        return max(1, min(1000, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 50


def loop_error_threshold(value=5) -> int:
    try:
        if isinstance(value, bool): return 5
        return max(1, min(1000, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 5


def normalize_loop_task_names(value) -> list[str]:
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(name.strip() for name in value if isinstance(name, str) and name.strip()))


def load_settings() -> dict:
    ensure_layout(); result = dict(DEFAULT_SETTINGS)
    try:
        saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig"))
        if isinstance(saved, dict): result.update(saved)
    except Exception: pass
    result["recovery_batch_size"] = recovery_batch_size(result.get("recovery_batch_size"))
    result["loop_error_threshold"] = loop_error_threshold(result.get("loop_error_threshold"))
    result["loop_task_names"] = normalize_loop_task_names(result.get("loop_task_names"))
    result["codex_model"] = env("CODEX_MODEL", "gpt-5.6-luna")
    result["codex_models"] = codex_models(result["codex_model"])
    return result


def save_settings(value: dict, *, api_key: str | None = None) -> None:
    ensure_layout(); merged = dict(DEFAULT_SETTINGS); merged.update(value)
    if "yingdao_connection" not in value:
        merged["yingdao_connection"] = load_settings()["yingdao_connection"]
    if merged["yingdao_connection"] not in ("key", "plugin", "fallback"):
        raise ValueError("请选择有效的影刀连接方式")
    model = merged.pop("codex_model", None)
    merged.pop("codex_models", None)
    if merged["ai_backend"] not in ("cli", "api"):
        raise ValueError("请选择有效的 AI 后端")
    if merged["ai_backend"] == "api":
        from .ai_backend import AIUnavailable, api_settings, read_key, save_key
        base, api_model = api_settings(merged["ai_api_base_url"], merged["ai_api_model"])
        merged["ai_api_base_url"], merged["ai_api_model"] = base, api_model
    else:
        # Keep the last saved API profile when switching to CLI.
        saved = load_settings()
        for field in ("ai_api_base_url", "ai_api_model"):
            merged[field] = saved[field]
    if model is not None:
        model = validate_codex_model(model)
    merged["recovery_batch_size"] = recovery_batch_size(merged.get("recovery_batch_size"))
    merged["loop_error_threshold"] = loop_error_threshold(merged.get("loop_error_threshold"))
    # A console opened before the list was added may still save the older form.
    names = value["loop_task_names"] if "loop_task_names" in value else load_settings()["loop_task_names"]
    merged["loop_task_names"] = normalize_loop_task_names(names)
    if merged["ai_backend"] == "api":
        if api_key:
            if api_key in base or api_key == api_model:
                raise AIUnavailable("请将 API Key 仅填在密钥输入框")
            save_key(base, api_key)
        elif api_key is not None:
            read_key(base)
    temp = SETTINGS_FILE.with_suffix(".tmp"); temp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8"); temp.replace(SETTINGS_FILE)
    if model is not None:
        save_codex_model(model)


ensure_layout()


def validate_codex_model(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", value.strip()):
        raise ValueError("Codex模型标识不能为空，且只能包含字母、数字、点、下划线、连字符、冒号和斜杠")
    return value.strip()


def codex_models(current: str) -> list[str]:
    cache = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "models_cache.json"
    models = []
    try:
        entries = json.loads(cache.read_text(encoding="utf-8-sig")).get("models", [])
        for entry in entries:
            if isinstance(entry, dict) and entry.get("visibility") == "list" and entry.get("slug"):
                models.append(validate_codex_model(entry["slug"]))
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return list(dict.fromkeys([current, *models]))


def save_codex_model(model: str) -> None:
    from .storage import anomaly_transaction, _atomic_write_text
    model = validate_codex_model(model)
    with anomaly_transaction():
        old = ENV_FILE.read_text(encoding="utf-8-sig") if ENV_FILE.exists() else ""
        expression = r"(?m)^[ \t]*CODEX_MODEL[ \t]*=.*$"
        replacement = "CODEX_MODEL=" + model
        if re.search(expression, old):
            updated = re.sub(expression, replacement, old)
        else:
            updated = old + ("\n" if old and not old.endswith("\n") else "") + replacement + "\n"
        if updated != old:
            _atomic_write_text(ENV_FILE, updated)
