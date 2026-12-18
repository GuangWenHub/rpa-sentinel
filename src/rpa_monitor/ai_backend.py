"""Shared structured AI requests and Windows credential storage."""
from __future__ import annotations

import base64
import ctypes as ct
from ctypes import wintypes as win
import hashlib
from http.client import HTTPException
import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import Request, HTTPRedirectHandler, ProxyHandler, build_opener


class AIUnavailable(RuntimeError):
    pass


def api_settings(base, model):
    if not isinstance(base, str) or not isinstance(model, str):
        raise AIUnavailable("请填写 Base URL 和 API 模型名")
    base = base.strip()
    try:
        url = urlsplit(base)
        port = url.port
        host = url.hostname
    except ValueError:
        raise AIUnavailable("Base URL 格式无效") from None
    if (not host or url.username is not None or url.password is not None
            or any(c.isspace() or ord(c) < 32 for c in base)
            or any(c in base for c in "\\?#")
            or (url.scheme != "https" and not (url.scheme == "http" and host in {"localhost", "127.0.0.1", "::1"}))):
        raise AIUnavailable("Base URL 必须为 HTTPS，HTTP 仅支持本机回环地址。请移除账号、查询参数和片段")
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority += f":{port}"
    model = model.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,255}", model):
        raise AIUnavailable("请填写有效的 API 模型名")
    return urlunsplit((url.scheme, authority, url.path.rstrip("/"), "", "")), model


class Credential(ct.Structure):
    _fields_ = [
        ("Flags", win.DWORD), ("Type", win.DWORD), ("TargetName", win.LPWSTR),
        ("Comment", win.LPWSTR), ("LastWritten", win.FILETIME), ("CredentialBlobSize", win.DWORD),
        ("CredentialBlob", ct.c_void_p), ("Persist", win.DWORD), ("AttributeCount", win.DWORD),
        ("Attributes", ct.c_void_p), ("TargetAlias", win.LPWSTR), ("UserName", win.LPWSTR),
    ]


def _credential_target(base):
    return "RPA Sentinel/OpenAI API/" + hashlib.sha256(base.encode("utf-8")).hexdigest()


def _win_credentials():
    if os.name != "nt":
        raise AIUnavailable("API Key 安全存储需要 Windows 凭据管理器")
    advapi = ct.WinDLL("Advapi32", use_last_error=True)
    advapi.CredReadW.argtypes = [win.LPCWSTR, win.DWORD, win.DWORD, ct.POINTER(ct.POINTER(Credential))]
    advapi.CredWriteW.argtypes = [ct.POINTER(Credential), win.DWORD]
    advapi.CredFree.argtypes = [ct.c_void_p]
    advapi.CredFree.restype = None
    return advapi


def validate_key(key):
    if not re.fullmatch(r"[!-~]{1,2560}", key):
        raise AIUnavailable("请填写 API Key，密钥不能含空白或换行")
    return key


def read_key(base):
    advapi = _win_credentials()
    value = ct.POINTER(Credential)()
    if not advapi.CredReadW(_credential_target(base), 1, 0, ct.byref(value)):
        code = ct.get_last_error()
        if code == 1168:
            raise AIUnavailable("当前 Base URL 没有已保存的 API Key，请填写密钥")
        raise AIUnavailable(f"无法读取 Windows 凭据（错误 {code}）")
    try:
        try:
            return validate_key(ct.string_at(value.contents.CredentialBlob, value.contents.CredentialBlobSize).decode("ascii"))
        except UnicodeError:
            raise AIUnavailable("已保存的 API Key 格式无效，请重新填写") from None
    finally:
        advapi.CredFree(value)


def save_key(base, key):
    blob = ct.create_string_buffer(validate_key(key).encode("ascii"))
    value = Credential(Type=1, TargetName=_credential_target(base), CredentialBlobSize=len(key),
                       CredentialBlob=ct.cast(blob, ct.c_void_p), Persist=2)
    try:
        if not _win_credentials().CredWriteW(ct.byref(value), 0):
            raise AIUnavailable(f"无法保存 Windows 凭据（错误 {ct.get_last_error()}）")
    finally:
        ct.memset(blob, 0, ct.sizeof(blob))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _chat(base, model, key, content, *, probe=False):
    payload = {"model": model, "messages": [{"role": "user", "content": content}]}
    if probe:
        payload["max_completion_tokens"] = 32
    endpoint = base if base.endswith("/chat/completions") else base + "/chat/completions"
    request = Request(endpoint, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                      headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
    try:
        handlers = [NoRedirect()]
        if urlsplit(base).hostname in {"localhost", "127.0.0.1", "::1"}:
            handlers.append(ProxyHandler({}))
        with build_opener(*handlers).open(request, timeout=15 if probe else 90) as response:
            body = response.read(1024 * 1024 + 1)
        if len(body) > 1024 * 1024:
            raise AIUnavailable("API 响应超过大小限制")
        choice = json.loads(body)["choices"][0]
        content = choice["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise AIUnavailable("API 模型未返回可用文本，请检查模型与接口兼容性")
        return content
    except HTTPError as error:
        status = error.code
        error.close()
        reason = {400: "请检查模型名和接口参数", 401: "请检查 API Key", 403: "密钥没有访问权限",
                  404: "请检查 Base URL 和模型名", 429: "达到频率或额度限制"}.get(status, "请检查服务状态")
        if 300 <= status < 400:
            reason = "接口返回重定向，请直接填写实际接口地址"
        raise AIUnavailable(f"API 请求失败（HTTP {status}），{reason}") from None
    except (TimeoutError, URLError, OSError, HTTPException):
        raise AIUnavailable("连接 API 失败，请检查网络、TLS 证书或服务超时") from None
    except (ValueError, KeyError, IndexError, TypeError):
        raise AIUnavailable("API 响应不是兼容的 Chat Completions 格式") from None


def test_connection(base, model, key=""):
    base, model = api_settings(base, model)
    _chat(base, model, validate_key(key) if key else read_key(base), "Reply only with OK.", probe=True)
    return {"ok": True}


def complete_structured(prompt, schema_path, screenshot_path="", *, settings=None, tools_disabled=False):
    """Use exactly the selected backend for a structured request."""
    from .config import load_settings
    from .codex_ai import run_structured

    settings = load_settings() if settings is None else settings
    backend = settings.get("ai_backend", "cli")
    if backend == "cli":
        if tools_disabled:
            return run_structured(prompt, schema_path, screenshot_path, tools_disabled=True)
        return run_structured(prompt, schema_path, screenshot_path)
    if backend != "api":
        raise AIUnavailable("AI 后端配置无效，请重新选择后端")
    base, model = api_settings(settings.get("ai_api_base_url", ""), settings.get("ai_api_model", ""))
    key = read_key(base)
    schema = json.loads(Path(schema_path).read_text(encoding="utf-8-sig"))
    prompt += "\n只返回符合以下 JSON Schema 的对象，不要附加代码围栏。\n" + json.dumps(schema, ensure_ascii=False)
    content = prompt
    if screenshot_path and Path(screenshot_path).is_file():
        with Path(screenshot_path).open("rb") as stream:
            data = stream.read(8 * 1024 * 1024 + 1)
        if len(data) > 8 * 1024 * 1024:
            raise AIUnavailable("异常截图超过 8 MB，无法发送给 API 模型")
        mime = "image/jpeg" if data.startswith(b"\xff\xd8") else "image/png"
        image = base64.b64encode(data).decode("ascii")
        content = [{"type": "text", "text": prompt},
                   {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image}"}}]
    try:
        value = json.loads(_chat(base, model, key, content))
    except ValueError:
        raise AIUnavailable("API 模型未返回有效 JSON，请检查模型的结构化输出能力") from None
    if not _matches(value, schema):
        raise AIUnavailable("API 模型返回的字段或类型不符合分析要求")
    # Strip any credential echoed by a gateway or model before returning evidence.
    def redact(item):
        if isinstance(item, str):
            return item.replace(key, "[已遮盖]")
        if isinstance(item, list):
            return [redact(child) for child in item]
        if isinstance(item, dict):
            return {name.replace(key, "[已遮盖]"): redact(child) for name, child in item.items()}
        return item
    value = redact(value)
    if not _matches(value, schema):
        raise AIUnavailable("API 模型返回了不可保存的分析字段")
    return value, model


def _matches(value, schema):
    """Validate the subset used by Sentinel's object, list and scalar schemas."""
    if schema.get("enum") is not None and value not in schema["enum"]:
        return False
    kind = schema.get("type")
    if kind == "object":
        fields = schema.get("properties", {})
        return (isinstance(value, dict) and set(schema.get("required", ())) <= value.keys()
                and (schema.get("additionalProperties") is not False or value.keys() <= fields.keys())
                and all(_matches(value[key], rule) for key, rule in fields.items() if key in value))
    if kind == "array":
        return isinstance(value, list) and all(_matches(item, schema["items"]) for item in value)
    return type(value) is {"string": str, "boolean": bool, "integer": int, "null": type(None)}.get(kind)
