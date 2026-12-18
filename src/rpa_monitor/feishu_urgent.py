"""18:00 机器人离线加急。仅发给同租户内已核验的当前飞书用户。"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import DATA_DIR, env

_BEIJING = timezone(timedelta(hours=8))
_SENSITIVE = re.compile(
    r"token|secret|password|passwd|cookie|bearer|access[ _-]?key|api[ _-]?key|"
    r"密钥|密码|口令|令牌|凭证|(?:ou|om|cli|sk|ak)[_-]|\d{7}|[A-Za-z0-9]{24}", re.I,
)


def _now() -> datetime:
    return datetime.now(_BEIJING)


def _window() -> str | None:
    now = _now()
    return now.date().isoformat() if (now.hour, now.minute) == (18, 0) else None


def _notification(names: list[str]) -> str:
    if not isinstance(names, list):
        return ""
    unique = dict.fromkeys(s.strip() for s in names if isinstance(s, str) and s.strip())
    if not unique:
        return ""
    labels = [
        s for s in unique if re.fullmatch(r"[\u4e00-\u9fffA-Za-z0-9 _().（）-]{1,40}", s)
        and not _SENSITIVE.search(s)
    ][:25]
    summary = "、".join(labels)
    if len(labels) < len(unique):
        summary += f"（另有 {len(unique) - len(labels)} 台未列名）"
    return f"RPA 异常哨兵 · 18:00 仍有 {len(unique)} 台机器人离线\n{summary}\n请检查机器人连接和登录状态。"


def _reserve(day: str) -> bool:
    # Commit before launching any subprocess. A crash or ambiguous response must
    # never result in a second message, call or SMS after a process restart.
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DATA_DIR / "feishu_urgent.sqlite3", timeout=3)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS reserved (day TEXT PRIMARY KEY)")
        return db.execute("INSERT OR IGNORE INTO reserved(day) VALUES (?)", (day,)).rowcount == 1


def _executable() -> str:
    # Use the native binary of the roster CLI install. Never interpolate shell commands.
    configured = env("LARK_CLI_PS1")
    entry = configured or shutil.which("lark-cli.exe") or shutil.which("lark-cli.cmd")
    if not entry:
        raise OSError
    path = Path(entry)
    if path.name.lower() in {"lark-cli.ps1", "lark-cli.cmd"}:
        path = path.parent / "node_modules" / "@larksuite" / "cli" / "bin" / "lark-cli.exe"
    if not path.is_absolute() or path.name.lower() != "lark-cli.exe" or not path.is_file():
        raise OSError
    return str(path)


class _Rejected(Exception):
    """Explicit negative response, never includes command, user ID or API text."""


class _Unconfirmed(Exception):
    """Timeout, invalid envelope or ambiguous command outcome."""


def _invoke(command: list[str], *, stdin: str = "", identity: str = "") -> dict:
    try:
        proc = subprocess.run(
            command, input=stdin, shell=False, capture_output=True, encoding="utf-8",
            timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={**os.environ, "LARKSUITE_CLI_NO_UPDATE_NOTIFIER": "1",
                 "LARKSUITE_CLI_NO_SKILLS_NOTIFIER": "1", "LARKSUITE_CLI_NO_TELEMETRY": "1"},
        )
        result = json.loads(proc.stdout)
    except OSError:
        raise _Rejected from None
    except (ValueError, subprocess.SubprocessError):
        raise _Unconfirmed from None
    if not isinstance(result, dict):
        raise _Unconfirmed
    if result.get("ok") is False:
        raise _Rejected
    if proc.returncode != 0:
        raise _Unconfirmed
    if not identity:  # whoami and auth status emit direct JSON.
        return result
    if (result.get("ok") is not True or result.get("identity") != identity
            or not isinstance(result.get("data"), dict)):
        raise _Unconfirmed
    return result["data"]


def _verified_self() -> tuple[list[str], str]:
    exe = _executable()
    me = _invoke([exe, "whoami", "--as", "user"])
    profile = me.get("profile")
    app = me.get("appId")
    delegated = me.get("onBehalfOf")
    if (me.get("identity") != "user" or me.get("available") is not True
            or not isinstance(profile, str) or not profile.strip()
            or not isinstance(app, str) or not app or not isinstance(delegated, dict)):
        raise _Rejected
    command = [exe, "--profile", profile]
    status = _invoke([*command, "auth", "status", "--json", "--verify"])
    identities = status.get("identities")
    user = identities.get("user") if isinstance(identities, dict) else None
    uid = delegated.get("openId")
    if (status.get("identity") != "user" or status.get("verified") is not True
            or status.get("appId") != app or not isinstance(user, dict)
            or not isinstance(uid, str) or not re.fullmatch(r"ou_[a-zA-Z0-9_-]{1,128}", uid)
            or user.get("openId") != uid):
        raise _Rejected
    # An app ID alone does not establish the same tenant.
    person = _invoke([*command, "api", "GET", "/open-apis/authen/v1/user_info",
                      "--as", "user", "--format", "json"], identity="user")
    key, union = person.get("tenant_key"), person.get("union_id")
    if (person.get("open_id") != uid or not isinstance(key, str) or not key.strip()
            or not isinstance(union, str) or not union.strip()):
        raise _Rejected

    # The bot's company directory excludes external contacts, even for an
    # externally shared bot. Query only this user, via stdin, never a group.
    # https://open.feishu.cn/document/develop-robots/add-bot-to-external-group
    matches = _invoke([*command, "api", "GET", "/open-apis/contact/v3/users/batch",
                       "--params", "-", "--as", "bot", "--format", "json"],
                      stdin=json.dumps({"user_ids": [uid], "user_id_type": "open_id"}),
                      identity="bot").get("items")
    if not isinstance(matches, list) or len(matches) != 1 or not isinstance(matches[0], dict):
        raise _Rejected
    member = matches[0]
    if (member.get("open_id") != uid or member.get("union_id") != union
            or member.get("is_cross_tenant", False) is not False
            or member.get("tenant_key", key) != key):
        raise _Rejected
    return command, uid


def send_offline_urgent(names: list[str], *, enabled: bool = False) -> dict:
    """One merged bot DM and at most one request per channel. Acceptance is not delivery."""
    result = {"message": "skipped", "phone": "skipped", "sms": "skipped"}

    def finish(status: str, reason: str = "") -> dict:
        return {**result, "status": status, "reason": reason}

    if enabled is not True:
        return finish("disabled")
    day = _window()
    if not day:
        return finish("outside_window")
    body = _notification(names)
    if not body:
        return finish("empty")
    try:
        if not _reserve(day):
            return finish("duplicate")
    except (OSError, sqlite3.Error):
        return finish("failed", "reservation_failed")
    try:
        command, uid = _verified_self()
    except (OSError, ValueError, _Rejected, _Unconfirmed):
        return finish("failed", "identity_unverified")

    if day != _window():
        return finish("outside_window")
    try:
        message = _invoke([*command, "im", "+messages-send", "--as", "bot",
                           "--user-id", uid, "--text", "-", "--idempotency-key",
                           f"sentinel-robot-offline-{day}", "--format", "json"],
                          stdin=body, identity="bot")
        mid = message.get("message_id")
        if not isinstance(mid, str) or not re.fullmatch(r"om_[a-zA-Z0-9_-]{1,128}", mid):
            raise _Unconfirmed
        result["message"] = "accepted"
    except _Rejected:
        result["message"] = "failed"
        return finish("failed", "message_rejected")
    except _Unconfirmed:
        result["message"] = "unknown"
        return finish("unknown", "message_unconfirmed")

    for channel in ("phone", "sms"):
        if day != _window():
            return finish("partial", "window_closed")
        try:
            reply = _invoke([*command, "im", "messages", f"urgent_{channel}", "--as", "bot",
                             "--message-id", mid, "--user-id-type", "open_id",
                             "--data", "-", "--format", "json"],
                            stdin=json.dumps({"user_id_list": [uid]}), identity="bot")
            invalid = reply.get("invalid_user_id_list", [])
            if not isinstance(invalid, list):
                raise _Unconfirmed
            result[channel] = "failed" if invalid else "accepted"
        except _Rejected:
            result[channel] = "failed"
        except _Unconfirmed:
            result[channel] = "unknown"
    if result["phone"] == result["sms"] == "accepted":
        return finish("accepted")
    return finish("partial", "urgent_unconfirmed" if "unknown" in result.values() else "urgent_rejected")
