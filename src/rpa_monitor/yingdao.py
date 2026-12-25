from __future__ import annotations

from http.client import HTTPException, IncompleteRead
import json
import re
from time import monotonic
from urllib.error import HTTPError, URLError
from tempfile import NamedTemporaryFile
from pathlib import Path
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener
from .config import SCREENSHOT_DIR, read_dotenv
from .plan_timeout import BASE, NoRedirect
from .rules import normalize_job


urlopen = build_opener(NoRedirect).open
TRANSIENT_HTTP = {408, 500, 502, 503, 504}


SCREENSHOT_FIELDS = ("errorScreenshot", "screenshotUrl", "errorScreenshotUrl", "imageUrl", "screenshots")
MAX_IMAGE_BYTES = 8 * 1024 * 1024


def without_image_links(job):
    """Signed links are transient. Only a local path belongs in the execution cache."""
    for key in SCREENSHOT_FIELDS:
        job.pop(key, None)
    return job


STATUS_CN = {
    "running": "运行中", "created": "等待调度", "waiting": "等待调度", "wait": "等待调度", "pending": "等待调度", "queued": "等待调度",
    "finish": "完成", "finished": "完成", "success": "完成", "completed": "完成",
    "stopping": "停止中", "cancelling": "停止中", "canceling": "停止中",
    "stop": "已停止", "stopped": "已停止", "cancel": "已停止", "cancelled": "已停止", "canceled": "已停止",
    "error": "异常", "failed": "异常", "fail": "异常", "timeout": "异常",
}


def status_cn(value) -> str:
    raw = str(value or "").strip().lower().replace("-", "_")
    return STATUS_CN.get(raw, str(value or "未知"))


class OpenAPIError(RuntimeError):
    """Keep only a numeric code and a safe description of the failure."""

    def __init__(self, code, message="", retry_after=None, *, transient=False, auth=False, timed_out=False, business=False):
        code = str(code)
        self.code = code if re.fullmatch(r"-?[0-9]{1,12}", code) else None
        self.expired = not auth and (self.code == "401" or bool(re.search(
            r"(?:token|令牌).{0,24}(?:过期|失效|无效|expired)|(?:expired|invalid).{0,16}(?:access.?token|token)",
            str(message), re.IGNORECASE)))
        self.limited = self.code == "429" or bool(re.search(
            r"请求过于频繁|访问过于频繁|请求限流|too many requests|rate limit exceeded", str(message), re.IGNORECASE))
        self.transient = transient
        self.auth = auth
        self.retry_after = retry_after
        if self.limited:
            reason = "OpenAPI 请求限流"
        elif self.expired:
            reason = "OpenAPI 令牌失效"
        elif timed_out:
            reason = "OpenAPI 请求超时，暂时不可用"
        elif self.transient:
            reason = "OpenAPI 网络或服务暂时不可用"
        elif auth:
            reason = "OpenAPI 鉴权失败"
        else:
            reason = "OpenAPI 请求被拒绝"
        if auth and self.code == "400" and not self.limited:
            kind = "业务码" if business else "HTTP"
            reason = f"影刀未签发 OpenAPI 令牌（{kind} 400），请核对哨兵版本和「巡检设置 → 影刀连接」的公有云凭据。"
        elif self.code:
            reason += f"（错误码 {self.code}）"
        super().__init__(reason)


def _request_json(req: Request, timeout: int, *, auth=False) -> dict:
    try:
        with urlopen(req, timeout=timeout) as response:
            status = response.getcode()
            if status != 200:
                raise OpenAPIError(status, transient=status in TRANSIENT_HTTP, auth=auth)
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        retry_after = exc.headers.get("Retry-After") if exc.headers else None
        exc.close()
        raise OpenAPIError(exc.code, retry_after=retry_after, transient=exc.code in TRANSIENT_HTTP, auth=auth) from None
    except (URLError, TimeoutError, ConnectionError, IncompleteRead) as exc:
        reason = exc.reason if isinstance(exc, URLError) else exc
        transient = isinstance(reason, (TimeoutError, ConnectionError, IncompleteRead))
        raise OpenAPIError(None, transient=transient, auth=auth, timed_out=isinstance(reason, TimeoutError)) from None
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise RuntimeError("OpenAPI 响应格式异常") from None
    if not isinstance(result, dict):
        raise RuntimeError("OpenAPI 响应格式异常")
    if result.get("success") is not True or str(result.get("code")) not in ("0", "200"):
        raise OpenAPIError(result.get("code"), result.get("message") or result.get("msg"), auth=auth, business=True)
    return result


class YingdaoClient:
    def __init__(self):
        settings = read_dotenv()
        self.base = settings.get("YINGDAO_API_BASE_URL", BASE).rstrip("/")
        if self.base != BASE:
            raise RuntimeError("影刀公有云 API 地址配置不正确")
        self.key_id = settings.get("YINGDAO_ACCESS_KEY_ID")
        self.key_secret = settings.get("YINGDAO_ACCESS_KEY_SECRET")
        if not self.key_id or not self.key_secret: raise RuntimeError(".env 缺少影刀 API 配置")
        self._token = ""
        self._refresh_at = 0.0

    def _post(self, path: str, payload: dict, auth: bool = True, *, require_data: bool = True) -> dict:
        headers = {"Content-Type": "application/json"}
        if auth: headers["Authorization"] = "Bearer " + self.token()
        req = Request(self.base + path, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=headers)
        result = _request_json(req, 45)
        if require_data and ("data" not in result or result["data"] is None):
            raise RuntimeError("影刀接口缺少有效 data")
        return result

    def token(self) -> str:
        if self._token and monotonic() < self._refresh_at:
            return self._token
        started = monotonic()
        # The documented GET takes both keys in the query. Never log the URL,
        # follow redirects, or attach these parameters to a business request.
        try:
            query = urlencode({"accessKeyId": self.key_id, "accessKeySecret": self.key_secret})
            req = Request(self.base + "/oapi/token/v2/token/create?" + query, method="GET",
                          headers={"Cache-Control": "no-store", "Accept": "application/json"})
            data = _request_json(req, 30, auth=True).get("data")
        except (HTTPException, OSError, ValueError):
            # Transport and URL parser exceptions may contain the entire target.
            raise OpenAPIError(None, auth=True) from None
        if not isinstance(data, dict) or not isinstance(data.get("accessToken"), str) or not data["accessToken"]:
            raise RuntimeError("影刀鉴权失败")
        try:
            lifetime = int(data.get("expiresIn", 7200))
        except (TypeError, ValueError, OverflowError):
            lifetime = 7200
        lifetime = lifetime if lifetime > 0 else 7200
        self._refresh_at = started + max(1, lifetime - min(60, lifetime / 10))
        self._token = data["accessToken"]
        return self._token

    def _read_job_page(self, body, before_request=None, rate_wait=None):
        path = "/oapi/dispatch/v2/job/list"
        auth_retried = False
        wait_attempt = 0
        while True:
            if before_request is not None:
                before_request()
            try:
                return self._post(path, body)
            except OpenAPIError as exc:
                if exc.auth:
                    raise
                if exc.expired and not auth_retried:
                    self._token = ""
                    auth_retried = True
                elif (exc.limited or exc.transient) and rate_wait is not None and wait_attempt < 2:
                    if exc.transient:
                        rate_wait(exc.retry_after, wait_attempt, transient=True)
                    else:
                        rate_wait(exc.retry_after, wait_attempt)
                    wait_attempt += 1
                else:
                    raise

    def list_jobs(self, begin: str, end: str, full: bool = True, size: int = 100, *,
                  before_request=None, rate_wait=None) -> list[dict]:
        from .execution_history import retain_failure
        from .failure_timeline import preserve
        cursor, by_id, seen_cursors = "", {}, set()
        self.last_list_pages = 0
        while True:
            body = {"triggerTimeBegin": begin, "triggerTimeEnd": end, "cursorDirection": "next", "cursorId": cursor, "size": max(1, min(size, 100)), "queryApi": False}
            data = self._read_job_page(body, before_request, rate_wait).get("data")
            self.last_list_pages += 1
            if not isinstance(data, dict) or not isinstance(data.get("dataList"), list) or not isinstance(data.get("hasData"), bool):
                raise RuntimeError("影刀分页数据格式异常，本轮查询未完成")
            for raw in data["dataList"]:
                if not isinstance(raw, dict) or not raw.get("jobUuid") or not raw.get("status"):
                    raise RuntimeError("影刀分页记录缺少执行 ID 或状态，本轮查询未完成")
                job = dict(raw)
                job["statusCn"] = status_cn(job.get("status"))
                previous = by_id.get(str(job["jobUuid"]), {})
                job.pop("failureEvents", None)
                if previous:
                    preserve(previous, job, job)
                evidence = retain_failure(previous, job)
                if evidence: job["firstFailure"] = evidence
                by_id[str(job["jobUuid"])] = normalize_job(job)
            if not full or not data["hasData"]:
                break
            next_id = data.get("nextId")
            if isinstance(next_id, bool) or not isinstance(next_id, (str, int)) or not next_id or str(next_id) == str(cursor) or str(next_id) in seen_cursors or not data["dataList"]:
                raise RuntimeError("影刀分页游标异常，本轮查询未完成")
            seen_cursors.add(str(next_id))
            cursor = next_id
        return list(by_id.values())

    def iter_task_runs(self, begin, end, before_request):
        """Read verified pageDTO/result contract of the official task history."""
        seen = set()
        expected = None
        for page in range(1, 101):
            before_request()
            result = self._post("/oapi/dispatch/v2/task/newest/list", {
                "startTime": begin, "endTime": end, "page": page, "size": 100,
            })["data"]
            if not isinstance(result, dict):
                raise RuntimeError("任务历史返回格式不明")
            info, rows = result.get("pageDTO"), result.get("result")
            if not isinstance(info, dict) or not isinstance(rows, list):
                raise RuntimeError("任务历史返回格式不明")
            total = info.get("total")
            if type(total) is not int or total < 0 or info.get("page") != page or (expected is not None and total != expected):
                raise RuntimeError("任务历史分页未能完整核对")
            expected = total
            for row in rows:
                uid = row.get("taskUuid") if isinstance(row, dict) else None
                if not uid or uid in seen:
                    raise RuntimeError("任务历史实例 ID 缺失或重复")
                seen.add(uid)
                yield row
            if len(seen) == total:
                return
            if not rows or len(seen) > total:
                break
        raise RuntimeError("任务历史未能在分页上限内完成")


    def query_job(self, job_uuid: str) -> dict:
        job = self._post("/oapi/dispatch/v2/job/query", {"jobUuid": job_uuid}).get("data") or {}
        job["statusCn"] = status_cn(job.get("status")); return normalize_job(job)

    def retry_job(self, job_uuid: str) -> dict:
        # Retry is an acknowledgement, not a record query: a successful response
        # may omit data and does not necessarily allocate a new execution ID.
        return self._post("/oapi/dispatch/v2/job/retry", {"jobUuid": job_uuid}, require_data=False).get("data") or {}

    def download_screenshot(self, url: str, job_uuid: str) -> str:
        if not url: return ""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", job_uuid):
            raise ValueError("截图标识无效")
        try:
            target = urlsplit(url)
            if (target.scheme != "https" or target.port not in (None, 443) or target.username is not None
                    or not re.fullmatch(r"(?:[a-z0-9-]+\.)*yingdao\.com|[a-z0-9-]+\.oss-cn-[a-z0-9-]+\.aliyuncs\.com",
                                        target.hostname or "")):
                raise ValueError
            # The same no-redirect opener as the API, without any API headers.
            with urlopen(Request(url, headers={"User-Agent": "RPA-Monitor/2.0"}), timeout=12) as response:
                if response.getcode() != 200:
                    raise ValueError
                data = response.read(MAX_IMAGE_BYTES + 1)
        except Exception:
            raise ValueError("影刀截图下载失败") from None
        png = data.startswith(b"\x89PNG\r\n\x1a\n") and data.endswith(b"IEND\xaeB\x60\x82")
        jpeg = data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")
        if len(data) > MAX_IMAGE_BYTES or not (png or jpeg):
            raise ValueError("截图不是受支持的 PNG 或 JPEG，或超过 8 MiB")
        if SCREENSHOT_DIR.resolve(strict=True) != SCREENSHOT_DIR.parent.resolve() / SCREENSHOT_DIR.name:
            raise ValueError("截图目录无效")
        path = SCREENSHOT_DIR / f"{job_uuid}.png"
        with NamedTemporaryFile(dir=SCREENSHOT_DIR, delete=False) as pending:
            temporary = Path(pending.name)
            try:
                pending.write(data)
                pending.close()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        return str(path)
