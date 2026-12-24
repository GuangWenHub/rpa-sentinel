"""Read authenticated retry relationships without inferring them from task names."""
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta, timezone
from time import monotonic, sleep

from .plan_timeout import ConsoleRateLimited, LoginExpired
from .failure_timeline import observation

BEIJING = timezone(timedelta(hours=8))


def _time(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    return stamp.astimezone(BEIJING) if stamp.tzinfo else stamp.replace(tzinfo=BEIJING)


def _bounds(day, end=None):
    return (datetime.combine(day, time.min).isoformat(" "),
            datetime.combine(end or day, time(23, 59, 59)).isoformat(" "))


def _latest_child(root):
    retries = root.get("retryList")
    if not isinstance(retries, list) or not retries:
        return None
    if any(not isinstance(row, dict) or not isinstance(row.get("jobUuid"), str)
           or not row["jobUuid"] or row["jobUuid"] == root["jobUuid"] for row in retries):
        return None
    if len({row["jobUuid"] for row in retries}) != len(retries):
        return None
    if len(retries) == 1:
        return retries[0]["jobUuid"]
    dated = [(_time(row.get("createTime") or row.get("startTime")), row["jobUuid"]) for row in retries]
    if any(stamp is None for stamp, _ in dated) or len({stamp for stamp, _ in dated}) != len(dated):
        return None
    return max(dated)[1]


class _BudgetExceeded(RuntimeError):
    pass


class ConsoleRetryLookup:
    def __init__(self, session, cached_jobs=(), *, now=None):
        self.session = session
        self.known_apps = {row.get("jobUuid"): row.get("robotUuid") for row in cached_jobs}
        self.now = now or datetime.now(BEIJING)
        self.calls = 0
        self.last_call = 0.0
        self.apps_by_day = {}
        self.failures = 0
        self.verified_children = defaultdict(dict)

    def _guard(self):
        if self.calls >= 180:
            raise _BudgetExceeded()
        sleep(max(0, 0.18 - (monotonic() - self.last_call)))
        self.calls += 1
        self.last_call = monotonic()

    def _read(self, rows):
        try:
            return list(rows)
        except (LoginExpired, ConsoleRateLimited, _BudgetExceeded):
            raise
        except (RuntimeError, OSError, ValueError):
            self.failures += 1
            return []

    def _apps(self, day):
        if day not in self.apps_by_day:
            rows = self._read(self.session.iter_application_history(*_bounds(day), self._guard))
            self.apps_by_day[day] = {row["jobUuid"]: row for row in rows}
        return self.apps_by_day[day]

    def _follow_parent(self, row):
        if row.get("followSceneInstUuid"):
            return row["followSceneInstUuid"]
        if "重试" not in str(row.get("remark") or ""):
            return None
        uid = row["taskUuid"]
        try:
            self._guard()
            detail = self.session.read_task_instance(uid)
        except (LoginExpired, ConsoleRateLimited, _BudgetExceeded):
            raise
        except (RuntimeError, OSError, ValueError):
            self.failures += 1
            return None
        if not isinstance(detail, dict):
            return None
        ids = {detail[key] for key in ("sceneInstUuid", "instUuid", "taskUuid", "uuid")
               if isinstance(detail.get(key), str) and detail[key]}
        if ids == {uid} and detail.get("sourceUuid") in (None, "", row.get("sourceUuid")):
            return detail.get("followSceneInstUuid")
        return None

    def find(self, originals):
        """Return only evidence linking exactly one retry ID to a known original."""
        matches = {}
        state = "checked"
        try:
            self._find(originals, matches)
        except LoginExpired:
            state = "expired"
        except (ConsoleRateLimited, _BudgetExceeded):
            state = "limited"
        if state == "checked" and self.failures:
            state = "partial"
        counts = Counter(match["jobUuid"] for match in matches.values())
        return {uid: match for uid, match in matches.items() if counts[match["jobUuid"]] == 1}, state

    def _find(self, originals, matches):
        located = {}
        for job in originals:
            stamp = _time(job.get("triggerTime"))
            if stamp is None or not job.get("robotUuid"):
                continue
            row = self._apps(stamp.date()).get(job["jobUuid"])
            if row and row.get("sceneInstUuid") and row.get("robotUuid") in (None, "", job["robotUuid"]):
                located[job["jobUuid"]] = (job, stamp, row)
        groups = defaultdict(list)
        for uid, (_, _, row) in located.items():
            if row.get("robotClientUuid"):
                groups[(row["sceneInstUuid"], row["robotClientUuid"])].append(uid)
        for (instance, machine), ids in groups.items():
            roots = {row["jobUuid"]: row for row in self._read(
                self.session.iter_instance_jobs(instance, machine, self._guard))}
            for uid in ids:
                root = roots.get(uid)
                if root is None:
                    continue
                # The list may establish membership without being orderable.
                # Keep only a same-app child or a child with matching cached identity.
                app = located[uid][0]["robotUuid"]
                retries = root.get("retryList")
                if isinstance(retries, list):
                    for row in retries:
                        child = row.get("jobUuid") if isinstance(row, dict) else None
                        if not isinstance(child, str) or not child or uid == child or len(child) > 200:
                            continue
                        identities = {value for value in (self.known_apps.get(child), row.get("robotUuid"))
                                      if isinstance(value, str) and value}
                        if identities == {app}:
                            item = {**row, "status": row.get("jobStatus") or row.get("status")}
                            self.verified_children[uid][child] = observation(item)
                if child := _latest_child(root):
                    matches[uid] = {"kind": "retry_list", "jobUuid": child, "originalInstanceUuid": instance}
        self._followed_instances(located, matches)

    def _followed_instances(self, located, matches):
        pending = [entry for uid, entry in located.items() if uid not in matches
                   and self.now.date() - timedelta(days=30) <= entry[1].date() <= self.now.date()]
        if not pending:
            return
        roots = {row["sceneInstUuid"] for _, _, row in pending}
        dates = {stamp.date() for _, stamp, _ in pending}
        plans = {}
        for day in sorted(dates):
            for row in self._read(self.session.iter_task_history(*_bounds(day), self._guard)):
                if row.get("taskUuid") in roots and row.get("sourceUuid"):
                    plans[row["taskUuid"]] = row["sourceUuid"]
        if not plans:
            return
        followed = defaultdict(dict)
        failures = self.failures
        low = min(dates)
        while low <= self.now.date():
            high = min(low + timedelta(days=4), self.now.date())
            for row in self._read(self.session.iter_task_history(
                    *_bounds(low, high), self._guard, plan_ids=sorted(set(plans.values())))):
                if row.get("sourceUuid") not in plans.values():
                    continue
                parent = self._follow_parent(row)
                child = row.get("taskUuid")
                if isinstance(parent, str) and parent in plans and child and child != parent and plans[parent] == row.get("sourceUuid"):
                    followed[parent][child] = row
            low = high + timedelta(days=1)
        if failures != self.failures:
            return
        for job, original_time, original in pending:
            parent = original["sceneInstUuid"]
            children = followed[parent]
            if len(children) != 1:
                continue
            child, row = next(iter(children.items()))
            stamp = _time(row.get("createTime"))
            if stamp is None or stamp <= original_time or stamp > self.now:
                continue
            parent_rows = self._app_matches(original_time.date(), parent, job["robotUuid"])
            child_rows = self._app_matches(stamp.date(), child, job["robotUuid"])
            if (len(parent_rows) == len(child_rows) == 1 and parent_rows[0]["jobUuid"] == job["jobUuid"]
                    and child_rows[0]["jobUuid"] != job["jobUuid"]):
                matches[job["jobUuid"]] = {"kind": "followed_instance", "jobUuid": child_rows[0]["jobUuid"],
                                           "originalInstanceUuid": parent, "retryInstanceUuid": child}

    def _app_matches(self, day, instance, robot):
        matches = []
        for app in self._apps(day).values():
            if app.get("sceneInstUuid") != instance:
                continue
            identity = app.get("robotUuid") or self.known_apps.get(app["jobUuid"])
            if not identity:
                return []
            if identity == robot:
                matches.append(app)
        return matches
