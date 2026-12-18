"""Authenticated console API transport and plan timeout write contract."""
from copy import deepcopy
from http.client import IncompleteRead
import json
from time import time
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, HTTPRedirectHandler

BASE = "https://api.yingdao.com"
DETAIL = "/api/dispatch/v2/schedule/detail"
SCHEDULE_LIST = "/api/dispatch/v2/schedule/list"
UPDATE = "/api/dispatch/v2/schedule/update/multi/robot/schedule"
TASK_DETAIL = "/api/dispatch/v3/scene/inst/process/detail"
TASK_DETAIL_V5 = "/api/dispatch/v5/inst/query/process/detail"
TASK_HISTORY = "/api/dispatch/v3/scene/inst/page"
APPLICATION_HISTORY = "/api/dispatch/v2/scene/inst/job/routine/view"
INSTANCE_JOBS_V5 = "/api/dispatch/v5/job/query/instance/robot/page"
PLAN_READ_PATHS = frozenset({SCHEDULE_LIST, DETAIL, TASK_HISTORY, APPLICATION_HISTORY, TASK_DETAIL, TASK_DETAIL_V5})
UPDATE_FIELDS = (
    "scheduleUuid", "robots", "enabled", "clientScope", "robotClientUuids",
    "robotClientGroup", "executeScope", "priority", "name", "type",
    "errorProcess", "retryTimes", "enabledWaitTimeout", "interval",
    "enableBeforeSkip", "waitTimeoutSettings", "enableGrantScheduleOp",
    "cronInterface", "stopTime", "stopCronInterface", "userGrantList",
    "userUuidList", "alarmConfigs", "enableCloudLog", "enableCloudScreenRecord",
)


class ProjectedPlan(dict):
    """Read-only browser projection. Hashes are attributes, never fields from a write DTO."""


class LoginExpired(RuntimeError):
    pass


class ConsoleReadError(RuntimeError):
    """Only safe classifications and numeric response codes go to the review UI."""

    def __init__(self, code=None, *, transient=False, retry_after=None):
        raw = str(code)
        self.code = raw if raw.isascii() and raw.removeprefix("-").isdecimal() and len(raw) <= 13 else None
        self.transient = transient
        self.retry_after = retry_after
        message = "控制台网络或服务暂时不可用" if transient else "控制台未确认读取成功"
        super().__init__(message + (f"（错误码 {self.code}）" if self.code else ""))


class ConsoleRateLimited(RuntimeError):
    def __init__(self, retry_after=None):
        self.retry_after = retry_after
        super().__init__("影刀控制台读取限流（429）")


class ConsoleSessionCache:
    """Application-memory session. Unknown expiration relies on server rejection."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.token = ""
        self.expires_at = None
        self.plans = {}

    def set(self, token, expires_at):
        ConsoleSession(token).clear()
        if self.token != token:
            self.clear()
        self.token = token
        self.expires_at = expires_at if type(expires_at) is int and expires_at > 0 else None

    def get(self):
        if self.expires_at is not None and self.expires_at <= time():
            self.clear()
        return self.token


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def duration(minutes):
    if type(minutes) is not int or not 1 <= minutes <= 15840:
        raise ValueError("时长必须为1分钟至11天")
    return minutes // 1440, minutes % 1440 // 60, minutes % 60


def minutes(settings, prefix):
    return sum(int(settings.get(prefix + key) or 0) * scale
               for key, scale in (("Day", 1440), ("Hour", 60), ("Min", 1)))


def validate_plan(original):
    """Fail closed on unknown contracts; never synthesize missing configuration."""
    if isinstance(original, ProjectedPlan):
        raise PermissionError("自动连接的只读计划不能用于保存")
    if not isinstance(original, dict) or not original.get("scheduleUuid"):
        raise ValueError("详情缺少计划ID")
    required = {"name", "type", "robots", "enabled", "clientScope", "executeScope",
                "cronInterface", "alarmConfigs"}
    if not required.issubset(original):
        raise ValueError("当前详情格式尚未验证，已阻止保存；需要先适配实际响应")
    if type(original["enabled"]) is not bool:
        raise ValueError("计划启用状态不明确，已阻止保存")
    if not any(key in original for key in ("robotClientUuids", "robotClientGroup")):
        raise ValueError("执行范围缺失，已阻止保存")
    robots = original["robots"]
    if not isinstance(robots, list) or any(not isinstance(row, dict) for row in robots):
        raise ValueError("计划应用配置无法识别")


def prepare(original, index, wait_enabled, wait_minutes, run_enabled, run_minutes):
    validate_plan(original)
    robots = original["robots"]
    if not 0 <= index < len(robots):
        raise ValueError("请选择计划内的应用")
    robot = robots[index]
    if not robot.get("robotUuid"):
        raise ValueError("应用身份缺失，已阻止保存")
    result = deepcopy(original)
    result["enabledWaitTimeout"] = bool(wait_enabled)
    if wait_enabled:
        d, h, m = duration(wait_minutes)
        result["waitTimeoutSettings"] = dict(waitTimeoutDay=d, waitTimeoutHour=h, waitTimeoutMin=m)
    target = result["robots"][index]
    target["enableRunTimeout"] = bool(run_enabled)
    if run_enabled:
        d, h, m = duration(run_minutes)
        target["runTimeoutSettings"] = dict(runTimeoutDay=d, runTimeoutHour=h, runTimeoutMin=m)
    return result


def timeout_view(plan):
    return {"wait": [plan.get("enabledWaitTimeout"),
                      minutes(plan.get("waitTimeoutSettings") or {}, "waitTimeout")],
            "run": [[r.get("robotUuid"), r.get("enableRunTimeout"),
                     minutes(r.get("runTimeoutSettings") or {}, "runTimeout")]
                    for r in plan.get("robots", [])]}


def update_payload(plan):
    """Project the detail snapshot onto the console editor's write contract."""
    payload = {key: deepcopy(plan[key]) for key in UPDATE_FIELDS if key in plan}
    payload["scheduleType"] = plan["type"]
    if "robotClientUuids" in payload:
        payload["robotClients"] = deepcopy(payload["robotClientUuids"])
    return payload


class ConsoleSession:
    def __init__(self, token, *, read_only=False):
        self.read_only = read_only
        token = token.strip()
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        if not token or any(c.isspace() for c in token):
            raise ValueError("请输入有效的控制台用户Token")
        self._token = token
        self._opener = build_opener(NoRedirect)
        self.history_rate_wait = None

    def clear(self):
        self._token = ""

    def _request(self, path, payload=None, query=None, *, envelope=False):
        if self.read_only and path not in PLAN_READ_PATHS:
            raise PermissionError("本轮授权仅限计划与历史读取")
        for attempt in range(3):
            try:
                return self._request_once(path, payload, query, envelope=envelope)
            except (ConsoleRateLimited, ConsoleReadError) as exc:
                if attempt == 2 or self.history_rate_wait is None or path not in PLAN_READ_PATHS:
                    raise
                if isinstance(exc, ConsoleReadError):
                    if not exc.transient:
                        raise
                    self.history_rate_wait(exc.retry_after, attempt, transient=True)
                else:
                    self.history_rate_wait(exc.retry_after, attempt)

    def _request_once(self, path, payload=None, query=None, *, envelope=False):
        if not self._token:
            raise ValueError("连接已清除，请重新输入Token")
        url = BASE + path + ("?" + urlencode(query) if query else "")
        request = Request(url, data=None if payload is None else
                          json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                          headers={"Authorization": "Bearer " + self._token,
                                   "Content-Type": "application/json", "Accept": "application/json",
                                   "timezone": "%2B08%3A00", "accept-language": "zh-CN"})
        try:
            with self._opener.open(request, timeout=30) as response:
                if response.status != 200:
                    raise ValueError()
                body = response.read(2_000_001)
                # A bounded HTTPResponse.read may reach EOF without raising IncompleteRead.
                remaining = getattr(response, "length", None)
                if len(body) < 2_000_001 and isinstance(remaining, int) and remaining > 0:
                    raise IncompleteRead(b"", remaining)
                data = json.loads(body.decode("utf-8"))
        except HTTPError as exc:
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            exc.close()
            if exc.code == 401:
                self.clear()
                raise LoginExpired("哨兵控制台请求未通过认证（401），请更新连接") from None
            if exc.code == 429:
                raise ConsoleRateLimited(retry_after) from None
            if path != UPDATE:
                raise ConsoleReadError(exc.code, transient=exc.code in (408, 500, 502, 503, 504),
                                       retry_after=retry_after) from None
            raise RuntimeError("影刀返回 HTTP 错误，请检查权限或连接") from None
        except (TimeoutError, ConnectionError, IncompleteRead, URLError) as exc:
            if path != UPDATE:
                reason = exc.reason if isinstance(exc, URLError) else exc
                raise ConsoleReadError(transient=isinstance(reason, (TimeoutError, ConnectionError, IncompleteRead))) from None
            raise RuntimeError("网络或HTTP请求失败；请检查连接，未自动重试") from None
        except Exception:
            raise RuntimeError("网络或HTTP请求失败；请检查连接，未自动重试") from None
        if isinstance(data, dict) and str(data.get("code")) == "401":
            self.clear()
            raise LoginExpired("哨兵控制台请求未通过认证（401），请更新连接")
        if isinstance(data, dict) and str(data.get("code")) == "429":
            raise ConsoleRateLimited()
        if not isinstance(data, dict) or data.get("success") is not True or str(data.get("code")) not in ("0", "200"):
            if path != UPDATE:
                raise ConsoleReadError(data.get("code") if isinstance(data, dict) else None)
            raise RuntimeError("影刀未确认业务成功；请核对登录有效期、企业及任务修改权限")
        return data if envelope else data.get("data")

    def iter_plans(self, before_request=lambda: None):
        all_seen = set()
        for enabled in (True, False):
            seen = set()
            total = None
            for page in range(1, 31):
                before_request()
                response = self._request(
                    SCHEDULE_LIST, payload={"enabled": enabled, "page": page, "size": 100},
                    envelope=True,
                )
                rows = response.get("data")
                pagination = response.get("page")
                page_total = pagination.get("total") if isinstance(pagination, dict) else None
                if (not isinstance(rows, list) or type(page_total) is not int or page_total < 0
                        or (total is not None and page_total != total)):
                    raise RuntimeError("影刀计划列表不完整，请刷新后重试。")
                total = page_total
                for row in rows:
                    plan_id = row.get("uuid") if isinstance(row, dict) else None
                    if not isinstance(plan_id, str) or not plan_id or plan_id in all_seen:
                        raise RuntimeError("影刀计划列表包含无效或重复 ID，请刷新后重试。")
                    seen.add(plan_id)
                    all_seen.add(plan_id)
                    yield row, enabled
                if len(seen) == total:
                    break
                if not rows or len(seen) > total:
                    raise RuntimeError("影刀计划列表不完整，请刷新后重试。")
            else:
                raise RuntimeError("未能在分页上限内核对全部计划。")

    def read_by_name(self, name):
        """Resolve a historical task name using both enabled and disabled plans."""
        matches = {row["uuid"] for row, _ in self.iter_plans() if row.get("name") == name}
        if len(matches) > 1:
            raise RuntimeError("找到多个同名计划，请选择带有计划 ID 的运行记录。")
        if not matches:
            raise RuntimeError("当前企业找不到同名计划，计划可能已改名或删除。")
        plan = self.read(next(iter(matches)))
        if plan.get("name") != name:
            raise RuntimeError("查询期间计划名称已变化，请刷新后重试。")
        return plan

    def read(self, schedule_id):
        result = self._request(DETAIL, query={"scheduleUuid": schedule_id})
        if not isinstance(result, dict):
            raise RuntimeError("影刀没有返回常规计划详情，请核对计划 ID")
        # The console GET takes scheduleUuid but returns uuid in its detail DTO.
        ids = [result[key] for key in ("uuid", "scheduleUuid")
               if result.get(key) not in (None, "")]
        if not ids or any(str(value) != schedule_id for value in ids):
            raise RuntimeError("影刀返回的计划 ID 与请求不一致，已停止操作")
        return {**result, "scheduleUuid": schedule_id}

    def _history(self, path, filters, identity, before_request):
        seen = set()
        expected = None
        for page in range(1, 101):
            before_request()
            result = self._request(path, payload={"page": page, "size": 100, **filters}, envelope=True)
            rows, meta = result.get("data"), result.get("page")
            total = meta.get("total") if isinstance(meta, dict) else None
            if (not isinstance(rows, list) or type(total) is not int or total < 0
                    or (expected is not None and expected != total)):
                raise RuntimeError("影刀控制台历史分页格式无法核对")
            expected = total
            for row in rows:
                uid = row.get(identity) if isinstance(row, dict) else None
                if not isinstance(uid, str) or not uid or uid in seen:
                    raise RuntimeError("影刀控制台历史分页包含缺失或重复 ID")
                seen.add(uid)
                yield row
            if len(seen) == total:
                return
            if not rows or len(seen) > total:
                break
        raise RuntimeError("影刀控制台历史分页未读完整")

    def iter_task_history(self, begin, end, before_request, *, plan_ids=()):
        filters = {"isLast": False, "createTimeBegin": begin, "createTimeEnd": end}
        if plan_ids:
            filters["scheduleUuidList"] = list(plan_ids)
        for row in self._history(TASK_HISTORY, filters, "uuid", before_request):
            yield {**row, "taskUuid": row["uuid"], "taskName": row.get("sceneName") or row.get("taskName")}

    def iter_application_history(self, begin, end, before_request):
        return self._history(APPLICATION_HISTORY, {"createTimeBegin": begin, "createTimeEnd": end},
                             "jobUuid", before_request)

    def iter_instance_jobs(self, instance_id, client_id, before_request):
        """Read the roots and their API-provided retryList from console detail."""
        seen = set()
        expected = None
        for page in range(1, 101):
            before_request()
            data = self._request(INSTANCE_JOBS_V5, query={"instUuid": instance_id,
                "robotClientUuid": client_id, "page": page, "size": 100})
            rows, total = (data.get("list"), data.get("total")) if isinstance(data, dict) else (None, None)
            if (not isinstance(rows, list) or type(total) is not int or total < 0
                    or (expected is not None and total != expected)):
                raise RuntimeError("影刀重试详情分页无法核对")
            expected = total
            for row in rows:
                uid = row.get("jobUuid") if isinstance(row, dict) else None
                if not isinstance(uid, str) or not uid or uid in seen:
                    raise RuntimeError("影刀重试详情执行 ID 缺失或重复")
                seen.add(uid)
                yield row
            if len(seen) == total:
                return
            if not rows or len(seen) > total:
                break
        raise RuntimeError("影刀重试详情分页未读完整")

    def read_task_instance(self, task_id):
        try:
            detail = self._request(TASK_DETAIL, query={"sceneInstUuid": task_id})
        except (LoginExpired, ConsoleRateLimited):
            raise
        except ConsoleReadError as exc:
            if exc.transient or exc.code in ("401", "403"):
                raise
            detail = None
        except RuntimeError:
            detail = None
        if not isinstance(detail, dict) or not detail:
            return self._request(TASK_DETAIL_V5, query={"instUuid": task_id})
        return detail

    def submit_update(self, plan):
        self._request(UPDATE, payload=update_payload(plan))

    def save(self, original, proposed):
        if original["scheduleUuid"] != proposed.get("scheduleUuid"):
            raise RuntimeError("计划 ID 已变化，已停止保存")
        current = self.read(original["scheduleUuid"])
        if current != original:
            raise RuntimeError("计划已变化，请重新读取后预览；本次未提交")
        try:
            self.submit_update(proposed)
        except LoginExpired:
            raise
        except RuntimeError:
            raise RuntimeError("保存未获明确确认，可能已受理；请重新读取核对，禁止直接重复提交") from None
        try:
            checked = self.read(original["scheduleUuid"])
        except LoginExpired:
            raise LoginExpired("保存已受理，但回读请求未通过认证。重新连接后先核对计划") from None
        except RuntimeError:
            raise RuntimeError("保存已受理，回读失败；请重新读取核对，勿重复保存") from None
        if timeout_view(checked) != timeout_view(proposed):
            raise RuntimeError("保存已受理，但回读超时值不一致；请到影刀控制台核对")
        for key in set(UPDATE_FIELDS) - {"robots", "enabledWaitTimeout", "waitTimeoutSettings"}:
            before, after = original.get(key), checked.get(key)
            if key in {"cronInterface", "stopCronInterface"} and isinstance(before, dict) and isinstance(after, dict):
                before = {field: value for field, value in before.items() if field != "nextTime"}
                after = {field: value for field, value in after.items() if field != "nextTime"}
            if before != after:
                raise RuntimeError("保存已受理，但其他计划配置回读有差异；请到控制台核对，勿重复保存")
        def app_config(plan):
            return [{field: app.get(field) for field in ("robotUuid", "settings")}
                    for app in plan["robots"]]

        if app_config(checked) != app_config(original):
            raise RuntimeError("保存已受理，但应用或参数回读有差异；请到控制台核对，勿重复保存")
        return checked
