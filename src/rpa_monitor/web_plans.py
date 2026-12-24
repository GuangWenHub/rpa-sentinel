"""Local Web plan review. Only server-held, explicitly confirmed previews may write."""

from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from queue import Empty, Queue
from threading import Event, Thread
from time import monotonic

from hashlib import sha256
from secrets import token_urlsafe
from threading import RLock
from time import sleep
from rpa_monitor.config import load_settings
from rpa_monitor.web_records import _display, iter_executions
from rpa_monitor.plan_browser_bridge import BrowserReadSession, BrowserUnavailable, PlanBrowserBridge, ReadBridge
from rpa_monitor.plan_timeout import ConsoleRateLimited, ConsoleReadError, ConsoleSession, ConsoleSessionCache, LoginExpired
from rpa_monitor.storage import record_diagnostic
from rpa_monitor.timeout_cache import EvidenceCache, custom_prompt, read_review, save_prompt, save_review
from rpa_monitor.timeout_batch import (
    Change, Target, Value, check_undo, config_hash, desired_value, execute_batch, read_ledger, read_value, undo_changes,
)
from rpa_monitor.timeout_suggestions import (
    CST, HistoryReadError, RequestBudget, RequestLimit, Sample, Stopped, Suggestion, analyze_formulas,
    calculate_formulas, collect_history, history_budget, moment, new_history_scan, plan_fields, read_plans,
    backtest, profile_lines, unusually_long, wait_for_read,
)


@dataclass(frozen=True)
class Adoption:
    step: int
    text: str
    source: str


@dataclass
class Field:
    plan_id: str
    name: str
    target: object
    current: object
    checked: bool = False
    text: str = ""
    source: str = ""
    edited: bool = False
    toggled: bool = False
    suggestion: object = None
    ai_value: int | None = None
    ai_note: str = ""
    note: str = "尚未核对历史"
    before_adoption: Adoption | None = None

    @property
    def execution(self):
        # A missing target represents an ambiguous application slot. Waiting always has a target.
        return self.target is None or bool(self.target.app_id)

    @property
    def incomplete(self):
        return self.suggestion is None or self.note.startswith((
            "历史样本核对中", "样本已核对", "上次核对进度", "未完成", "当前值已变动", "达到本轮读取上限"))


ROUTES = frozenset({"plans", "plan-command", "plan-detail"})
_CHANGED = "草稿或计划已更新，请刷新后再操作。"


def _lines(text):
    return "\n".join(_display(line, 2000) for line in text.splitlines())


class WebPlans:
    """One shared workspace across browser tabs. Workers never mutate drafts directly."""

    def __init__(self, *, cache=None):
        self.lock = RLock()
        self.running = self.closed = self.auto_renew = False
        self.save_due = 0
        self.preview = self.notice = None
        self.version = token_urlsafe(12)
        self.status = dict(connection="插件可自动只读，写入或撤回需先连接影刀并重新读取计划。",
                           plan="1. 读取计划：等待开始", history="2. 核对历史：等待计划",
                           formula="3. 计算公式：等待历史", ai="4. AI 分析：等待公式")
        self.cache = cache if cache is not None else ConsoleSessionCache()
        self.events = Queue()
        self.stop = Event()
        self.stop_write = Event()
        self.busy = self.writing = False
        self.bridge = None
        self.browser_inventory = self.browser_reading = False
        self.retry_at = self.retry_until = 0
        self.plans, self.fields, self.by_target = {}, {}, {}
        self.bases = {}
        self.adoption_step = 0
        self.review_started = False
        self.last_review = {}
        self.failures = []
        self.rows = set()
        self.advanced = {}
        self.inventory_valid = False
        self.history_cache = {}
        self.generation_keys = set()
        self.sample_scan = None
        self.sample_fields = {}
        self.sample_windows = {}
        self.sample_complete = False
        self.active_step = ""
        self.last_progress = monotonic()
        self.continuing = False
        self.continue_keys = set()
        self.read_cache = ConsoleSessionCache()
        self.unverified_renewals = 0
        self.paired = self.renewing = False
        self.waiting_step = self.resume_step = ""

    def manual_console(self):
        """Only the explicit, in-memory authorization can be used by recovery sync."""
        with self.lock:
            if load_settings().get("yingdao_connection") == "key" or not (token := self.cache.get()):
                return None
        owner = self

        class ManualConsole(ConsoleSession):
            def _request(self, *args, **kwargs):
                with owner.lock:
                    if owner.cache.get() != token:
                        self.clear()
                        raise LoginExpired()
                try:
                    return super()._request(*args, **kwargs)
                except LoginExpired:
                    with owner.lock:
                        if owner.cache.get() == token:
                            owner.cache.clear()
                            owner.inventory_valid = False
                            owner.preview = None
                    raise

        return ManualConsole(token)

    def forget(self):
        with self.lock:
            if self.busy or self.writing or self.bridge or self.waiting_step or self.resume_step:
                raise ValueError("请先停止计划核对或等待写入回读结束。")
            self.stop_step()
            self.plans.clear()
            self.fields.clear()
            self.by_target.clear()
            self.advanced.clear()
            self.bases.clear()
            self.failures.clear()
            self.last_review.clear()
            self.history_cache.clear()
            self.sample_scan, self.sample_fields, self.sample_windows = None, {}, {}
            self.save_due = 0
            self.sample_complete = self.review_started = self.inventory_valid = False
            self.notice = self.preview = None
            self.version = token_urlsafe(12)
            self.status.update(plan="1. 读取计划：等待开始", history="2. 核对历史：等待计划",
                               formula="3. 计算公式：等待历史", ai="4. AI 分析：等待公式",
                               connection="已清除计划缓存，请重新读取。")

    def activate(self):
        if self.review_started:
            return
        self.review_started = True
        if self.plans:
            return
        self.last_review = read_review()
        for uid, plan in self.last_review.items():
            try:
                group = []
                for saved in plan["fields"]:
                    row = dict(saved)
                    row["target"] = Target(**row["target"]) if row["target"] else None
                    if value := row["current"]:
                        parts = tuple(map(tuple, value["parts"])) if value["parts"] is not None else None
                        row["current"] = Value(**{**value, "parts": parts})
                    if suggestion := row["suggestion"]:
                        samples = [Sample(s["scene"], s["job"], *(moment(s[k]) for k in ("triggered", "start", "end")),
                                          s.get("verified_at"))
                                   for s in suggestion["samples"]]
                        if any(not (s.triggered and s.start and s.end) for s in samples):
                            continue
                        row["suggestion"] = Suggestion(**{**suggestion, "samples": samples,
                            "range_end": moment(suggestion["range_end"])})
                    if row.get("before_adoption"):
                        prior = Adoption(**row["before_adoption"])
                        self.adoption_step = max(self.adoption_step, prior.step)
                        row["before_adoption"] = prior
                    elif ("before_adoption" not in row and row.get("edited") and row.get("toggled")
                          and row.get("source") in ("公式", "AI（人工采纳）") and row.get("suggestion")):
                        # Older drafts have no pre-click checkbox state. Only an explicit
                        # cancellation returns them to the formula and removes the check.
                        value = row["suggestion"].value
                        row["before_adoption"] = Adoption(0, str(value) if value else "", "公式" if value else "")
                    group.append(Field(**row))
                    if group[-1].ai_note == "等待分析":
                        group[-1].ai_note = "上次分析中断，可继续"
                    if group[-1].note.startswith(("历史样本核对中", "样本已核对")):
                        group[-1].note = "上次核对进度待恢复，请连接后继续"
                self.plans[uid] = {"name": plan["name"], "enabled": plan["enabled"],
                                   "executeScope": plan.get("executeScope"), "updateTime": plan.get("updateTime")}
                self.bases[uid] = plan["basis"]
                self.fields[uid] = group
                self.by_target.update({field.target: field for field in group if field.target})
            except (KeyError, TypeError, ValueError):
                continue
        if self.plans:
            self.status["connection"] = "当前为上次计划草稿 · 直接读取计划可自动连接，写入前须手动授权并刷新"
            fields = list(self.by_target.values())
            total = sum(map(len, self.fields.values()))
            self.status["plan"] = f"1. 本地记录：{len(self.plans)} 个计划，{total} 个字段，{total - len(fields)} 个身份待核实"
            self.status["history"] = "2. 核对历史：读取计划后可继续上次进度"
            self.review_counts()

    def review_counts(self):
        fields = list(self.by_target.values())
        ready = [f for f in fields if not f.incomplete and f.suggestion.value is not None]
        self.status["formula"] = (f"3. 计算公式：已有 {len(ready)} 项有效结果，"
                                   f"{sum(f.incomplete for f in fields)} 项历史或公式未完成")
        self.status["ai"] = (f"4. AI 分析：{sum(f.ai_value is not None for f in ready)} 项数值建议，"
                              f"{sum(self.matches(f, 5) for f in ready)} 项需人工复核，"
                              f"{sum(self.matches(f, 4) for f in ready)} 项未完成"
                              if ready else "4. AI 分析：当前草稿等待有效公式")

    def mark_review(self):
        self.version = token_urlsafe(12)
        self.preview = None
        if self.review_started and self.plans and not self.save_due:
            self.save_due = monotonic() + 3

    def persist_review(self):
        self.save_due = 0
        def dump(field):
            row = asdict(field)
            if suggestion := row["suggestion"]:
                if suggestion["range_end"]:
                    suggestion["range_end"] = suggestion["range_end"].isoformat()
                for sample in suggestion["samples"]:
                    for key in ("triggered", "start", "end"):
                        sample[key] = sample[key].isoformat()
            return row

        try:
            rows = {row["uuid"]: self.last_review[row["uuid"]] for row, _ in self.failures
                    if row["uuid"] in self.last_review}
            rows.update({uid: {"name": plan["name"], "enabled": plan["enabled"], "basis": self.bases[uid],
                               "executeScope": plan.get("executeScope"), "updateTime": plan.get("updateTime"),
                               "fields": [dump(field) for field in self.fields[uid]]}
                         for uid, plan in self.plans.items()})
            save_review(rows)
            self.last_review = rows
        except (KeyError, OSError, ValueError):
            self.status["history"] = "本地复核缓存保存失败，请检查数据目录。"
            return False
        return True

    def replay_history(self):
        def worker(_):
            from rpa_monitor.timeout_replay import application_cache_summary, build_replay_report, saved_replay_review
            sections = (application_cache_summary(), build_replay_report(), saved_replay_review())
            self.emit("replay", "\n\n".join(filter(None, sections)))
        self.run(worker, step="replay", require_session=False)


    def connect_browser(self, *, allow_renewal=True):
        if not allow_renewal and (self.busy or self.waiting_step or self.resume_step or self.bridge):
            self.status["connection"] = "计划页正在核对或等待授权。请先完成本轮，或点击「停止当前步骤」。"
            return
        if self.browser_reading or self.retry_at:
            return
        if self.writing or (self.busy and self.active_step != "history" and not self.waiting_step):
            return
        self.close_bridge()
        self.read_cache.clear()
        self.unverified_renewals = 0
        try:
            self.bridge = PlanBrowserBridge({
                "id": None, "name": "", "cacheSession": True, "authOnly": True,
                "allowReadRenewal": allow_renewal and self.auto_renew,
            })
        except OSError:
            self.status["connection"] = "本地接收端口被占用，请关掉其他哨兵窗口后再试。"
            return
        self.deadline = monotonic() + 120
        self.status["connection"] = "两分钟内在影刀页面打开「哨兵计划查看」并点「手动授权给哨兵」。"

    def close_bridge(self):
        self.paired = self.renewing = False
        if self.bridge:
            self.bridge.close()
            self.bridge = None

    def finish_read_access(self):
        self.retry_at = self.retry_until = 0
        self.close_bridge()
        self.read_cache.clear()
        self.waiting_step = self.resume_step = ""

    def stop_step(self):
        self.stop.set()
        self.continuing = False
        if self.waiting_step or self.bridge:
            self.status["connection"] = "自动重连已停止，已完成的进度已保留"
        self.finish_read_access()

    def read_token(self):
        return self.read_cache.get() or self.cache.get()

    def wait_for_authorization(self, step):
        self.waiting_step = step
        self.inventory_valid = False
        self.cache.clear()
        self.preview = None
        self.read_cache.clear()
        if self.paired and self.unverified_renewals >= 2:
            self.close_bridge()
            self.status["connection"] = "更新两次授权仍未通过核验，进度已保留。请确认原企业的计划列表可读后重新连接。"
        elif self.paired and self.bridge.request_renewal():
            self.renewing = True
            self.deadline = monotonic() + 120
            self.status["connection"] = "正等待原影刀标签页更新授权 · 可在原标签页刷新计划列表，更新后自动继续"
        elif self.bridge is None or self.paired:
            self.connect_browser()

    def accept_connection(self, result):
        self.preview = None
        automatic = self.renewing
        self.renewing = False
        self.paired = isinstance(self.bridge.watch_id, str)
        if not self.paired:
            self.close_bridge()
        session = result.get("session") or {}
        try:
            token = session.get("token", "")
            if not isinstance(token, str) or not 0 < len(token) <= 4096:
                raise ValueError()
            # A renewed grant is never shared with the dashboard, write or undo.
            target = self.read_cache if automatic else self.cache
            target.set(token, session.get("expiresAt"))
            if not target.get():
                raise ValueError()
        except (ValueError, AttributeError):
            self.close_bridge()
            self.status["connection"] = "未取得可用的哨兵授权。请在影刀原标签页打开计划列表，再连接扩展。"
            return
        if automatic:
            self.unverified_renewals += 1
        else:
            self.read_cache.clear()
        self.deadline = monotonic() + 120
        self.inventory_valid = False
        self.resume_step = self.waiting_step
        self.waiting_step = ""
        if self.active_step == "history" and not self.stop.is_set():
            self.resume_step = "history"
            self.stop.set()
        if self.resume_step:
            self.status["connection"] = "已收到授权，正在重新核对计划访问范围"
        else:
            self.history_cache = {}
            self.sample_scan, self.sample_fields, self.sample_windows = None, {}, {}
            self.sample_complete = False
            mode = "本轮可自动重连" if self.paired else "单次连接"
            self.status["connection"] = f"已收到授权 · {mode} · 请点击「1. 读取计划」验证访问权限"
            self.status["plan"] = "1. 读取计划：可开始"

    def clear_session(self):
        self.stop_step()
        self.preview = None
        self.cache.clear()
        self.history_cache = {}
        self.sample_scan, self.sample_fields, self.sample_windows = None, {}, {}
        self.sample_complete = False
        self.continuing = False
        self.inventory_valid = False
        self.status["connection"] = "影刀登录连接已清除"


    def shutdown(self):
        with self.lock:
            self.closed = True
            if self.save_due:
                self.persist_review()
            self.clear_session()
            self.stop_write.set()

    def _pump(self):
        # Keep authorization timeouts, renewal, checkpoints and writes alive after tab close.
        while True:
            with self.lock:
                try:
                    if not self.closed:
                        self.poll()
                except Exception as error:
                    self.stop_step()
                    ref = record_diagnostic("plan-timeout:events", error)
                    self.status["connection"] = f"计划处理异常，进度已保留 · 诊断编号 {ref}"
                if self.closed or not (self.busy or self.writing or self.bridge or self.retry_at or
                                       self.resume_step or self.save_due or not self.events.empty()):
                    self.running = False
                    return
            sleep(0.16)

    def _wake(self):
        if not self.running:
            self.running = True
            Thread(target=self._pump, name="plan-review", daemon=True).start()

    def poll(self):
        while True:
            try:
                kind, args = self.events.get_nowait()
            except Empty:
                break
            self._event(kind, args)
        if self.bridge:
            result = self.bridge.result()
            if result is not None:
                self.accept_connection(result)
            elif monotonic() >= self.deadline and (not self.paired or self.renewing or not self.busy):
                was_paired = self.paired
                self.close_bridge()
                self.read_cache.clear()
                if self.waiting_step:
                    self.status["connection"] = "未收到更新的授权，进度已保留。点「连接影刀」并点扩展后自动继续"
                elif was_paired:
                    self.status["connection"] = "本轮自动重连已结束 · 可重新连接以开启下一轮"
                else:
                    self.status["connection"] = "两分钟内未收到扩展响应，请重新点击连接影刀"
        if self.retry_at and not self.busy and monotonic() >= self.retry_at:
            self.retry_at = 0
            self.resume_step, self.waiting_step = self.waiting_step, ""
        if self.resume_step and not self.busy and not self.writing:
            step, self.resume_step = self.resume_step, ""
            if step == "plans":
                self.load_plans()
            else:
                fields = [self.by_target[key] for key in self.sample_fields if key in self.by_target]
                if fields and not self.sample_complete:
                    self.start_generation(fields, verify_login=True)
                else:
                    self.finish_read_access()
                    self.status["connection"] = "核对范围已变化，请重新读取计划"
        if self.save_due and monotonic() >= self.save_due:
            self.persist_review()

    def emit(self, kind, *args):
        self.events.put((kind, args))

    def run(self, job, *, write=False, step="", require_session=True):
        if self.writing or self.busy or self.waiting_step or (self.bridge and not self.paired):
            return False
        reading = step in ("plans", "history") and not write
        token = self.read_token() if reading else self.cache.get()
        automatic = reading and not self.paired and (not token or (step == "history" and self.browser_inventory))
        if self.browser_inventory and (write or (require_session and not reading)):
            self.status["connection"] = "只读计划不可提交或撤回，请手动连接并重新读取。"
            return False
        if require_session and not token and not automatic:
            if reading and self.paired:
                self.wait_for_authorization(step)
                return False
            self.status["connection"] = "请先连接影刀控制台"
            return False
        if not reading:
            self.finish_read_access()
        if write:
            self.writing = True
            self.stop_write.clear()
        else:
            self.busy = True
            self.stop.clear()
            self.active_step = step
            self.last_progress = monotonic()
        self.browser_reading = automatic
        retry_until = self.retry_until
        if automatic:
            self.status["connection"] = "浏览器自动连接中 · 仅读取计划与历史，可随时停止"
        def worker():
            session = reader = None
            try:
                if automatic:
                    try:
                        reader = ReadBridge(retry_until=retry_until)
                    except OSError as exc:
                        raise BrowserUnavailable("setup") from exc
                    session = BrowserReadSession(reader, self.stop)
                elif require_session:
                    session = ConsoleSession(token, read_only=reading)
                job(session)
            except BrowserUnavailable as exc:
                if self.stop.is_set():
                    self.emit("stopped")
                elif exc.args in (("manual",), ("offline",), ("missing",)):
                    self.emit("browser_login" if exc.args == ("manual",) else "browser_offline")
                else:
                    self.emit("paused", "请核对哨兵插件配对与本机端口" if exc.args == ("setup",)
                              else "未收到插件响应，请在浏览器中开启哨兵自动连接，已保留进度")
            except Stopped:
                self.emit("stopped")
            except LoginExpired:
                self.emit("expired")
            except RequestLimit as exc:
                self.emit("paused", str(exc))
            except Exception as exc:
                ref = record_diagnostic("plan-timeout:" + (step or "write"), exc.__cause__ or exc)
                reason = str(exc) if isinstance(exc, (HistoryReadError, ConsoleReadError, ConsoleRateLimited)) else type(exc).__name__
                self.emit("error", write, reason, ref)
            finally:
                if session:
                    session.clear()
                if reader:
                    reader.close()
                self.emit("finished", write)
        Thread(target=worker, daemon=True).start()
        return True

    def load_plans(self):
        if self.busy or self.writing or self.waiting_step or (self.bridge and not self.paired):
            return
        if self.paired and self.inventory_valid:
            self.finish_read_access()
            if not self.cache.get():
                self.status["connection"] = "上轮只读授权已释放，请连接影刀开始新一轮"
                return
        if not self.read_token() and self.paired:
            self.wait_for_authorization("plans")
            return
        self.inventory_valid = False
        self.preview = None
        self.status["plan"] = "1. 读取计划：正在读取"
        def worker(session):
            plans, failures = read_plans(session, RequestBudget(self.stop),
                lambda n, total: self.emit("plan_progress", f"计划详情 {n}/{total}"),
                lambda text: self.emit("plan_progress", text))
            self.emit("plans", plans, failures)
        self.run(worker, step="plans")

    def _event(self, kind, args):
        self.last_progress = monotonic()
        if kind == "replay":
            self._notice("本地历史回测", args[0])
        elif kind == "plans":
            if not self.stop.is_set():
                self.unverified_renewals = 0
                self.browser_inventory = self.browser_reading
                self.retry_until = 0
                self.apply_plans(*args)
                if self.browser_inventory:
                    self.status["connection"] = self.status["connection"] + " · 插件只读"
        elif kind == "plan_progress":
            self.status["plan"] = "1. 读取计划：" + args[0]
        elif kind == "history":
            self.status["history"] = "2. 核对历史：" + args[0]
        elif kind == "scan_created":
            if self.sample_fields:
                self.sample_scan = args[0]
        elif kind in ("samples_ready", "samples_partial"):
            scan = self.sample_scan
            if scan is None:
                return
            self.sample_windows = args[0]
            self.sample_complete = kind == "samples_ready"
            total = sum(len(scan.samples[target]) for target in self.sample_windows)
            state = "完成" if self.sample_complete else "30 天核对完成，正在补查样本不足的项目"
            self.status["history"] = f"2. 核对历史：{state}，{len(self.sample_windows)} 项就绪，共 {total} 条字段样本"
            if scan.checkpoint_warning is True:
                self.status["history"] = self.status["history"] + " · 本地进度保存失败"
            for key, days in self.sample_windows.items():
                field = self.by_target[key]
                field.note = f"样本已核对：{len(scan.samples[key])} 条 / {days} 天，待计算公式"
            self.status["formula"] = "3. 计算公式：可开始"
            self.mark_review()
        elif kind == "ai_progress":
            self.status["ai"] = "4. AI 分析：" + args[0]
        elif kind == "advanced":
            self.advanced.update(args[0])
        elif kind == "formula":
            self.apply_formula(*args)
        elif kind == "ai":
            key, value, note = args
            field = self.by_target.get(key)
            if field:
                field.ai_value, field.ai_note = value, note
                self.mark_review()
        elif kind == "browser_recovered":
            self.retry_until = 0
        elif kind in ("expired", "browser_login", "browser_offline") and self.browser_reading:
            if self.stop.is_set():
                return
            now = monotonic()
            if not self.retry_until:
                self.retry_until = now + 180
            if now >= self.retry_until:
                self.continuing = False
                self.finish_read_access()
                self.step_status("未完成，已保留进度。请在浏览器核实影刀登录后继续。")
                self.status["connection"] = "未能恢复只读连接，已停止本次重连"
            else:
                self.waiting_step = self.active_step
                self.retry_at = min(self.retry_until, now + (12 if kind == "browser_login" else 1))
                self.step_status("连接恢复后会自动核对计划并继续")
                self.status["connection"] = ({
                    "browser_login": "请在浏览器影刀页完成登录或验证，三分钟内自动接续",
                    "browser_offline": "正在重连浏览器，请确保浏览器运行且插件已开启",
                    "expired": "影刀连接已更新，正在自动核验计划范围",
                }[kind])
        elif kind == "expired":
            if self.active_step in ("history", "plans") and not self.writing:
                if not self.stop.is_set() and not self.resume_step:
                    self.step_status("哨兵请求未通过认证（401），更新授权后自动继续")
                    self.wait_for_authorization(self.active_step)
            else:
                self.clear_session()
                self.status["connection"] = "哨兵请求未通过认证（401），请重新连接并核实操作结果"
        elif kind == "history_reconnected":
            if not self.stop.is_set():
                self.inventory_valid = True
                self.unverified_renewals = 0
                self.status["connection"] = "已核对原计划，正在从上次进度继续"
        elif kind in ("stopped", "paused", "error"):
            if not self.resume_step:
                self.continuing = False
                self.finish_read_access()
            if kind == "error" and args[0]:
                self.status["connection"] = "本地账本或写入流程中断，请先查批次记录，再回读影刀。"
                return
            if kind == "error":
                _, reason, ref = args
                message = f"未完成：{reason}" + (f" · 诊断编号 {ref}" if ref else "")
            else:
                message = args[0] if kind == "paused" else "未完成：已停止，已保留进度"
            self.step_status(message)
            for key in self.generation_keys:
                field = self.by_target.get(key)
                if field:
                    if self.active_step != "ai" and field.note.startswith("历史样本核对中"):
                        field.note = message + (" · 显示上次结果" if field.suggestion else "")
                    if self.active_step == "ai" and field.ai_note == "等待分析":
                        field.ai_note = "未完成"
            self.mark_review()
        elif kind == "batch":
            batch, expired = args
            self.inventory_valid = False
            if expired:
                self._event("expired", ())
            self.write_summary(batch, expired)
        elif kind == "undo_preview":
            changes, skipped, batch_id = args
            if not self.stop.is_set():
                self.stage(changes, undo=batch_id, skipped=skipped)
        elif kind == "finished":
            if args[0]:
                self.writing = False
                if self.cache.get() and not self.busy and not self.closed:
                    self.load_plans()
            else:
                done_step = self.active_step
                if self.browser_reading and not self.waiting_step and not self.resume_step:
                    if self.stop.is_set():
                        self.status["connection"] = "自动读取已停止，保留已有进度"
                    elif done_step == "history" and self.sample_complete:
                        self.status["connection"] = "历史核对完成 · 插件只读连接已释放"
                    elif self.status["connection"].startswith("浏览器自动连接中"):
                        self.status["connection"] = "自动读取已结束，请查看当前步骤的提示"
                self.browser_reading = False
                self.busy = False
                self.active_step = ""
                self.generation_keys.clear()
                if not self.waiting_step and not self.resume_step:
                    if done_step == "history" and self.sample_complete:
                        renewed = bool(self.read_cache.get())
                        self.finish_read_access()
                        if renewed:
                            self.status["connection"] = "历史核对完成 · 本轮只读授权已释放，提交前请重新连接并读取计划"
                    elif done_step == "plans" and self.paired:
                        self.deadline = monotonic() + 120
                        self.status["connection"] = self.status["connection"] + " · 两分钟内开始核对历史可自动重连"
                if done_step in ("plans", "ai", "history") and self.save_due:
                    self.save_due = 0
                    self.persist_review()
                if self.continuing and done_step == "history" and self.sample_complete and not self.stop.is_set():
                    self.compute_formulas()
                    self.finish_continuation()
                if not self.inventory_valid and self.cache.get() and self.status["connection"].startswith("保存结束"):
                    self.load_plans()

    def step_status(self, text):
        key, name = {"plans": ("plan", "1. 读取计划"), "ai": ("ai", "4. AI 分析"),
                     "replay": ("connection", "离线历史回测"), "undo": ("connection", "撤回核对")
                     }.get(self.active_step, ("history", "2. 核对历史"))
        self.status[key] = f"{name}：{text}"

    def apply_plans(self, plans, failures):
        self.continuing = False
        self.sample_scan, self.sample_fields, self.sample_windows = None, {}, {}
        self.sample_complete = False
        previous, old_plans = self.by_target, self.plans
        old_bases = self.bases
        self.plans, self.failures, self.fields, self.by_target = plans, failures, {}, {}
        self.bases = {uid: config_hash(plan) for uid, plan in plans.items()}
        for uid, plan in plans.items():
            group = []
            for name, target in plan_fields(plan):
                current = None
                try:
                    if target:
                        current = read_value(plan, target)
                except ValueError:
                    pass
                old = previous.get(target)
                field = Field(uid, name, target, current)
                if old and current is not None:
                    same_basis = (old.current == current and self.bases[uid] == old_bases.get(uid)
                                  and old_plans[uid].get("enabled") == plan.get("enabled")
                                  and old_plans[uid].get("updateTime") == plan.get("updateTime"))
                    if same_basis:
                        field.suggestion, field.ai_value, field.ai_note = old.suggestion, old.ai_value, old.ai_note
                        field.note = old.note
                        field.checked, field.toggled = old.checked, old.toggled
                        field.before_adoption = old.before_adoption
                        field.text, field.source = old.text, old.source
                    if old.edited and (same_basis or old.source == "手填"):
                        field.text, field.source, field.edited = old.text, old.source, True
                    if old.current != current:
                        field.checked = False
                        field.note = "当前值已变动，请重新核对"
                if target:
                    self.by_target[target] = field
                if current is None:
                    field.note = "当前值或应用槽位身份待核实"
                group.append(field)
            self.fields[uid] = group
        self.inventory_valid = True
        self.status["plan"] = f"1. 读取计划：完成，{len(plans)} 个计划，{len(failures)} 个待核实"
        self.status["history"] = "2. 核对历史：可开始"
        self.review_counts()
        self.status["connection"] = f"影刀已连接 · 已核对 {len(plans)} 个普通计划 · {len(failures)} 个详情待核实"
        self.mark_review()

    def start_generation(self, fields, *, verify_login=False):
        if not fields or self.busy or (not self.inventory_valid and not verify_login):
            return
        verify_login = verify_login or self.browser_inventory or not (self.read_token() or self.paired)
        selected = {field.target: field.name for field in fields if field.target and field.current is not None}
        if not selected:
            return
        self.mark_review()
        self.generation_keys = set(selected)
        reset = self.sample_scan is None or self.sample_fields.keys() != selected.keys() or self.sample_complete
        if reset:
            self.sample_scan = None
            self.sample_windows = {}
        self.sample_complete = False
        self.sample_fields = selected
        plans = dict(self.plans)
        names = {uid: plan["name"] for uid, plan in plans.items()}
        names.update({row["uuid"]: row.get("name") for row, _ in self.failures})
        name_counts = Counter(names.values())
        for field in fields:
            if field.target not in selected:
                continue
            field.note = "历史样本核对中" + (" · 显示上次结果" if field.suggestion else "")
        self.status["history"] = "2. 核对历史：" + ("正在启动" if reset else "继续上次进度")
        self.status["formula"] = "3. 计算公式：等待本轮样本"
        cache = self.history_cache
        previous = self.sample_scan
        def worker(session):
            scan = previous
            if verify_login:
                budget = history_budget(self.stop, self.emit)
                if scan is not None:
                    scan.bind_session(session, budget)
                else:
                    session.history_rate_wait = lambda after, attempt, **kwargs: wait_for_read(
                        budget, lambda text: self.emit("history", text), after, attempt, source="影刀控制台", **kwargs)
                self.emit("history", "正在核对新授权可访问的计划")
                try:
                    visible = {row["uuid"]: row.get("name") for row, _ in session.iter_plans(budget)}
                    required = {target.plan_id for target in selected}
                    if not required <= visible.keys():
                        raise HistoryReadError("新授权无法访问原计划集合，请连接原企业和有权限的账号")
                    # A newly visible duplicate can invalidate name-only evidence.
                    related = {names[uid] for uid in required}
                    original = {uid: name for uid, name in names.items() if name in related}
                    current = {uid: name for uid, name in visible.items() if name in related}
                    if original != current:
                        raise HistoryReadError("计划名称或同名计划范围已变化，请重新读取计划")
                    for index, uid in enumerate(sorted(required), 1):
                        budget()
                        live = session.read(uid)
                        if (config_hash(live) != config_hash(plans[uid]) or
                                any(live.get(k) != plans[uid].get(k) for k in ("name", "enabled", "updateTime"))):
                            raise HistoryReadError("计划已变化，请重新读取计划后继续")
                        self.emit("history", f"重新核对原计划配置 {index}/{len(required)}")
                except (LoginExpired, BrowserUnavailable, Stopped, HistoryReadError, ConsoleRateLimited, ConsoleReadError):
                    raise
                except Exception as exc:
                    raise HistoryReadError("未能核实计划清单或配置，请重新读取计划") from exc
                self.emit("history_reconnected")
                if isinstance(session, BrowserReadSession):
                    # A successful list alone cannot reset a failing history page's deadline.
                    session.recovered = lambda: self.emit("browser_recovered")
            if scan is None:
                scan = new_history_scan(session, plans, name_counts, self.stop, self.emit, cache)
                self.emit("scan_created", scan)
            else:
                scan.bind_session(session, history_budget(self.stop, self.emit))
            self.emit("samples_ready", collect_history(scan, selected, self.emit))
        self.run(worker, step="history")

    def continue_analysis(self, fields, include_ai=False):
        if self.busy or self.writing or not self.inventory_valid or self.waiting_step:
            return
        fields = [f for f in fields if f.current is not None]
        self.continue_ai = include_ai
        self.continue_keys = {f.target for f in fields}
        cutoff = datetime.now(CST) - timedelta(days=1)
        pending = [f for f in fields if f.incomplete or not f.suggestion.range_end
                   or f.suggestion.range_end < cutoff]
        if pending:
            self.continuing = True
            self.start_generation(pending)
        else:
            self.finish_read_access()
            self.finish_continuation()

    def finish_continuation(self):
        self.continuing = False
        valid = [f for key, f in self.by_target.items() if key in self.continue_keys
                 and f.suggestion and f.suggestion.value is not None]
        if valid and self.continue_ai:
            self.analyze_fields(valid)
        elif valid:
            self.status["ai"] = f"4. AI 分析：本次仅核对历史和公式，已有 {len(valid)} 项有效公式，可单独分析"
        else:
            self.status["ai"] = "4. AI 分析：没有可分析的公式，请查看样本明细"

    def compute_formulas(self):
        if not self.sample_windows or self.busy or self.writing:
            return
        ready = calculate_formulas(self.sample_scan, self.sample_windows,
                                   lambda _, key, result, auto: self.apply_formula(key, result, auto), auto=True)
        count = sum(result.value is not None for result in ready.values())
        self.status["formula"] = f"3. 计算公式：完成，有效 {count} 项，无法计算 {len(ready) - count} 项"
        self.status["ai"] = "4. AI 分析：可开始" if count else "4. AI 分析：没有可分析的公式"
        if self.review_started:
            self.save_due = 0
            if self.persist_review() and self.sample_complete:
                self.sample_scan.finish_checkpoint()

    def analyze_fields(self, valid):
        if not valid or self.busy or self.writing:
            return
        names = {field.target: field.name for field in valid}
        results = {field.target: field.suggestion for field in valid}
        plans = dict(self.plans)
        for field in valid:
            field.ai_note = "等待分析"
        self.mark_review()
        self.generation_keys = set(results)
        self.status["ai"] = "4. AI 分析：正在启动"
        self.run(lambda _: analyze_formulas(plans, names, results, self.stop, self.emit, disk=EvidenceCache()),
                 step="ai", require_session=False)

    def visible_fields(self):
        return [field for field in self.by_target.values() if id(field) in self.rows]

    def apply_formula(self, target, suggestion, auto):
        field = self.by_target.get(target)
        if not field:
            return
        if field.suggestion != suggestion:
            field.ai_value, field.ai_note = None, ""
            if field.before_adoption is not None:
                field.before_adoption = None
                field.edited, field.checked, field.toggled = False, False, True
        field.suggestion = suggestion
        field.note = suggestion.reason or ("有偏长样本，请复核" if unusually_long(suggestion.samples) else "公式已就绪")
        check = backtest(suggestion.samples, wait=not target.app_id) if suggestion.value is not None else None
        if check and check.exceeded:
            field.note = f"请复核：后期 {check.tested} 条正常记录中 {check.exceeded} 条超过前期公式 {check.limit} 分钟"
        if not field.edited:
            if suggestion.value is None:
                field.text, field.source, field.checked = "", "", False
            else:
                field.text, field.source = str(suggestion.value), "公式"
                if not field.toggled:
                    field.checked = auto and self.plans[field.plan_id]["enabled"] and (
                        not field.current.enabled or suggestion.value > field.current.minutes)
        self.mark_review()

    @staticmethod
    def matches(field, category):
        if not category:
            return True
        if field.incomplete:
            return category == 3
        if field.suggestion.value is None:
            return category == 2
        if category == 1:
            return True
        if field.ai_value is not None:
            return False
        return category == (5 if field.ai_note.startswith("人工复核：") else 4)

    def can_adopt(self, field):
        return (id(field) in self.rows and field.checked and field.current is not None
                and not field.edited and not field.incomplete)

    def plan_picks(self, uid):
        picks = []
        for field in self.fields[uid]:
            if not self.can_adopt(field):
                continue
            picked = field.ai_value if field.ai_value is not None else field.suggestion.value if field.suggestion else None
            if picked is not None and (not field.current.enabled or picked > field.current.minutes):
                picks.append((field, picked))
        return picks

    def adopt_plan(self, uid):
        self.apply_adoptions(self.plan_picks(uid))

    def apply_adoptions(self, picks):
        if self.writing or not picks:
            return
        self.adoption_step += 1
        for field, picked in picks:
            field.before_adoption = Adoption(self.adoption_step, field.text, field.source)
            field.text, field.edited = str(picked), True
            field.source = "AI（人工采纳）" if field.ai_value is not None else "公式（已采纳）"
        self.mark_review()

    def undo_plan(self, uid):
        visible = [f for f in self.fields[uid] if f.before_adoption and id(f) in self.rows]
        if visible:
            step = max(f.before_adoption.step for f in visible)
            self.undo_adoptions([f for f in visible if f.before_adoption.step == step])

    def undo_adoptions(self, fields):
        if self.writing:
            return
        for field in fields:
            prior = field.before_adoption
            if not prior or id(field) not in self.rows:
                continue
            field.text, field.source = prior.text, prior.source
            field.edited, field.before_adoption = False, None
            if prior.step == 0:
                field.checked, field.toggled = False, True
        self.mark_review()

    def uncheck_visible(self):
        if self.writing:
            return
        for field in self.visible_fields():
            if field.checked:
                field.checked, field.toggled = False, True
        self.mark_review()


    def samples(self, fields):
        out = []
        for field in fields:
            out.append(f'{self.plans[field.plan_id]["name"]} · {field.name}')
            out.append(field.note)
            if field.ai_note:
                out.append("AI：" + field.ai_note)
            suggestion = field.suggestion
            if suggestion:
                out.append(f"核对最近 {suggestion.days} 天，合格 {len(suggestion.samples)} 条")
                if suggestion.range_end:
                    begin = suggestion.range_end - timedelta(days=suggestion.days)
                    out.append(f"核对区间 {begin:%Y-%m-%d %H:%M} 至 {suggestion.range_end:%Y-%m-%d %H:%M}（北京时间）")
                out.extend(f"{k} · {v} 次触发" for k, v in suggestion.excluded.items())
                out.extend(profile_lines(suggestion, wait=not field.target.app_id))
                if suggestion.samples:
                    long = unusually_long(suggestion.samples)
                    out.extend(f"{sample.start:%Y-%m-%d %H:%M:%S} → {sample.end:%Y-%m-%d %H:%M:%S}  "
                               f"{sample.seconds / 60:.2f} 分钟  {'[偏长] ' if sample.job in long else ''}"
                               f"任务 {sample.scene} / 应用执行 {sample.job}" for sample in suggestion.samples)
            out.append("")
        return _lines("\n".join(out))

    def preview_changes(self):
        changes, omitted = [], 0
        for group in self.fields.values():
            for field in group:
                if not field.checked:
                    continue
                if id(field) not in self.rows or (field.incomplete and field.source != "手填"):
                    omitted += 1
                    continue
                if not field.text or field.current is None:
                    continue
                after = desired_value(field.current, field.target, field.text)
                if after != field.current:
                    plan = self.plans[field.plan_id]
                    basis = "" if field.source == "手填" else self.bases[field.plan_id]
                    changes.append(Change(field.target, plan["name"], field.name, field.current,
                                          after, field.source, basis, plan["enabled"]))
        return changes, omitted


    def write_summary(self, batch, expired=False):
        counts = Counter(row["status"] for row in batch["plans"])
        summary = " · ".join(f"{key} {count}" for key, count in counts.items())
        self.status["connection"] = ("哨兵授权未通过，请重新连接 · " if expired else "保存结束 · ") + summary
        if not self.stop_write.is_set():
            self._notice("批次结果", self.batch_text(batch))

    @staticmethod
    def batch_text(batch):
        lines = [f"批次 {batch['id']} · {batch['at']}"]
        if batch.get("undo"):
            lines.append("撤回原批次 " + batch["undo"])
        def label(value):
            return f"{value['minutes']} 分钟" if value["enabled"] else "无（不限制）"

        for row in batch["plans"]:
            lines.extend([f"{row['name']} · {row['status']}", row["message"]])
            for field in row["fields"]:
                lines.append(f"{field['field_name']}：{label(field['before'])} → {label(field['after'])}（{field['source']}）")
            lines.extend([*row["skipped"], ""])
        return "\n".join(lines)

    def _notice(self, title, text):
        self.notice = {"id": token_urlsafe(8), "title": title, "text": _lines(text)}

    @property
    def idle(self):
        return not (self.busy or self.writing or self.waiting_step or self.resume_step or
                    (self.bridge and not self.paired))

    def writable(self):
        return bool(self.inventory_valid and self.cache.get() and not self.browser_inventory
                    and not self.read_cache.get() and self.idle)

    @staticmethod
    def _change(row):
        return {"plan": _display(row.plan_name), "field": _display(row.field_name),
                "wait": not row.target.app_id, "before": row.before.label(),
                "after": row.after.label(), "source": _display(row.source)}

    def stage(self, changes, *, omitted=0, undo="", skipped=()):
        if not changes:
            self.preview = None
            if undo:
                self._notice("没有可撤回的变更", "\n".join(skipped))
                return
            raise ValueError(f"没有可提交的变更。已排除不可见或未完成核对的 {omitted} 项。")
        # The browser receives a short-lived reference and display data only.
        self.preview = {"token": token_urlsafe(), "deadline": monotonic() + 300,
                        "version": self.version, "changes": tuple(changes), "undo": undo,
                        "grant": sha256(self.cache.get().encode()).digest(), "omitted": omitted,
                        "skipped": [_display(item) for item in skipped]}

    def confirm(self, body):
        preview = self.preview
        if (not preview or body.get("token") != preview["token"] or
                monotonic() >= preview["deadline"] or preview["version"] != self.version or
                preview["grant"] != sha256(self.cache.get().encode()).digest()):
            raise ValueError("预览已失效或已使用，请核对批次记录后重新预览。")
        changes, undo = preview["changes"], preview["undo"]
        if not undo and tuple(self.preview_changes()[0]) != changes:
            raise ValueError("筛选范围已改变，请重新预览。")
        self.preview = None
        if not undo:
            for row in changes:
                field = self.by_target[row.target]
                field.text = str(row.after.minutes) if row.after.enabled else "无"
                field.before_adoption = None
                field.source, field.edited = row.source, True
            self.mark_review()

        def worker(session):
            result = execute_batch(session, changes, undo=undo, stop=self.stop_write,
                report=lambda row: self.emit("history", f"写入回读：{row['name']} · {row['status']}"))
            self.emit("batch", *result)
        self.inventory_valid = False
        self.run(worker, write=True)

    @staticmethod
    def _batch(batch_id):
        batches = read_ledger()
        for index, batch in enumerate(batches):
            if batch["id"] == batch_id:
                return batch, undo_changes(batch, later=batches[index + 1:])
        raise ValueError("未找到该批次，请刷新后重试。")

    def request_undo(self, body):
        batch, changes = self._batch(body.get("batch"))
        indices = body.get("indices")
        if (not isinstance(indices, list) or not indices or
                any(type(i) is not int or not 0 <= i < len(changes) for i in indices)
                or len(set(indices)) != len(indices)):
            raise ValueError("请选择本批可撤回的字段。")
        selected = [changes[i] for i in indices]
        if [self._change(row) for row in selected] != body.get("selected"):
            raise ValueError("可撤回范围已变化，请重新选择。")

        def worker(session):
            kept, skipped = check_undo(session, selected, RequestBudget(self.stop))
            self.emit("undo_preview", kept, skipped, batch["id"])
        self.preview = None
        self.run(worker, step="undo")

    @staticmethod
    def _category(f):
        if f.incomplete:
            return 3
        if f.suggestion.value is None:
            return 2
        if f.ai_value is None:
            return 5 if f.ai_note.startswith("人工复核：") else 4
        return 1

    def _field(self, index, f):
        s = f.suggestion
        valid = f.current is not None and f.target is not None
        change = valid and f.text and (not f.incomplete or f.source == "手填")
        try:
            changed = bool(change and desired_value(f.current, f.target, f.text) != f.current)
        except ValueError:
            changed = False
        return {"id": index, "name": _display(f.name), "wait": not f.execution,
                "current": f.current.label() if valid else "待核实", "valid": valid,
                "minutes": f.current.minutes if valid and f.current.enabled else 0,
                "formula": s.value if s else None, "ai": f.ai_value, "checked": f.checked,
                "draft": _display(f.text, 10), "source": _display(f.source), "edited": f.edited,
                "adopted": bool(f.before_adoption), "note": _display(f.note), "reason": _display(f.ai_note),
                "count": len(s.samples) if s else None, "days": s.days if s else None,
                "category": self._category(f), "changed": changed}

    def _groups(self):
        for uid, plan in sorted(self.plans.items(), key=lambda row: row[1]["name"]):
            yield uid, plan["name"], plan["enabled"], self.fields[uid]
        for plan, enabled in self.failures:
            yield plan["uuid"], plan.get("name") or plan["uuid"], enabled, []

    def _projection(self, key_only, previous=None):
        from rpa_monitor import storage
        from rpa_monitor.timeout_cache import SALVAGE
        preview = self.preview
        if preview and (monotonic() >= preview["deadline"] or not self.cache.get() or key_only):
            self.preview = preview = None
        connected = bool(self.cache.get()) and not key_only
        data = {"salvage": (storage.DATA_DIR / SALVAGE).is_file(),
                "version": self.version, "active": self.active_step, "elapsed": int(monotonic() - self.last_progress),
                "busy": self.busy, "writing": self.writing, "idle": self.idle, "connected": connected,
                "renew": self.auto_renew, "pairing": bool(self.bridge), "restricted": key_only,
                "reading": self.browser_reading or bool(self.retry_at),
                "canStop": bool(self.bridge or self.waiting_step or (self.busy and not self.stop.is_set())),
                "valid": self.inventory_valid and not key_only, "writable": self.writable() and not key_only,
                "canCalculate": bool(self.sample_scan and self.sample_windows),
                "status": {k: _display(v) for k, v in self.status.items()},
                "notice": self.notice, "preview": None,
                "advanced": [{"name": _display(name), "id": _display(uid)}
                             for uid, name in sorted(self.advanced.items(), key=lambda row: row[1])]}
        if preview:
            data["preview"] = {key: preview[key] for key in ("token", "omitted", "skipped", "undo")}
            data["preview"]["changes"] = [self._change(c) for c in preview["changes"]]
        if previous != self.version:
            data["groups"] = [{"id": uid, "name": _display(name), "enabled": enabled,
                               "fields": [self._field(i, f) for i, f in enumerate(group)]}
                              for uid, name, enabled, group in self._groups()]
        return data

    def _scope(self, body):
        """Recompute the visible field set for this tab. Never trust a submitted mutation list."""
        tab, kind, category = (body.get(k, 0) for k in ("tab", "kind", "category"))
        term = body.get("term", "")
        if (type(tab) is not int or tab not in (0, 1, 2) or type(kind) is not int or kind not in (0, 1, 2)
                or type(category) is not int or category not in range(7) or not isinstance(term, str)):
            raise ValueError("筛选条件无效。")
        term = term.strip().lower()
        self.rows = set()
        for uid, name, enabled, group in self._groups():
            if tab != (0 if enabled else 1):
                continue
            for f in group:
                if kind and f.execution != (kind == 1):
                    continue
                if term not in f"{_display(name)} {_display(f.name)}".lower():
                    continue
                if (bool(f.text) if category == 6 else self.matches(f, category)):
                    self.rows.add(id(f))
        return self.visible_fields()

    def _selection(self, body, visible):
        ids = body.get("fields")
        if ids is None:
            return visible
        if not isinstance(ids, list) or not ids:
            raise ValueError("请先选中当前范围内的字段。")
        picks = []
        for pair in ids:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError(_CHANGED)
            uid, index = pair
            if (not isinstance(uid, str) or type(index) is not int or index < 0 or
                    index >= len(self.fields.get(uid, ())) or id(self.fields[uid][index]) not in self.rows):
                raise ValueError(_CHANGED)
            picks.append(self.fields[uid][index])
        if len(set(map(id, picks))) != len(picks):
            raise ValueError(_CHANGED)
        return picks

    def _salvage(self):
        """Read-only historical evidence, never inserted into current plans or drafts."""
        from rpa_monitor.storage import read_json
        from rpa_monitor.timeout_cache import SALVAGE, scope
        from rpa_monitor.timeout_suggestions import _analysis_key, formula
        report = read_json(SALVAGE, {}, initialize=False)
        if not report or report.get("scope") != scope() or report.get("version") != 1:
            raise ValueError("此账号没有可核验的离线恢复记录。")
        settings, prompt = load_settings(), custom_prompt()
        cache = report["analysis"]
        stamp = moment(report["asOf"])
        lines, records = [], []
        matched = values = formulas = 0
        for item in sorted(report["records"], key=lambda row: (row["name"], row["app"])):
            uid, app, name = item["plan"], item["app"], _display(item["name"])
            rows = [Sample(sid, jid, moment(t), moment(start), moment(end), verified)
                    for sid, jid, t, start, end, verified in item["samples"]]
            value = formula(rows, wait=not app) if len(rows) >= 5 else None
            if value != item["formula"]:
                raise ValueError("恢复记录与独立复算值不一致。")
            key = item.get("key")
            field_name = f"最大执行时间 · 应用 {app[:8]}" if app else "最大等待时间"
            if value and app and self.inventory_valid and item["basis"] == self.bases.get(uid):
                # A unique signature identifies the exact slot, model, prompt, dates,
                # formula and samples. Neither a display name nor an app ID is proof.
                result = Suggestion(value, rows, item["days"], "", item["excluded"], stamp)
                hits = []
                for f in self.fields.get(uid, []):
                    if f.target and f.target.app_id == app:
                        candidate = _analysis_key(f.target, self.plans[uid], f.name, result, settings, prompt)
                        if candidate in cache:
                            hits.append((candidate, f.name))
                if len(hits) == 1:
                    key, field_name = hits[0]
            record = {"plan": name, "field": _display(field_name), "wait": not app, "count": len(rows),
                      "days": item["days"], "formula": value, "matched": False, "ai": None, "reason": ""}
            records.append(record)
            lines.append(f'{name} · {_display(field_name)}')
            lines.append(f'{item["days"]} 天 · {len(rows)} 条合格样本 · ' +
                         (f"历史公式 {value} 分钟" if value else "样本不足 5 条"))
            if value:
                formulas += 1
                if key and key in cache:
                    minutes, reason = cache[key]
                    record.update(matched=True, ai=minutes, reason=_display(reason, 1000))
                    matched += 1
                    values += int(minutes is not None)
                    label = f"AI 建议 {minutes} 分钟" if minutes is not None else "AI 建议人工复核"
                    lines.append(f"{label} · {_display(reason, 1000)}")
                else:
                    lines.append("未核实原应用槽位或模型签名，未关联 AI。")
            lines.append("")
        heading = (f"历史截止 {stamp:%Y-%m-%d %H:%M:%S} · {len(report['records'])} 个有样本字段 · "
                   f"{formulas} 个公式 · {matched} 项 AI 准确匹配（数值 {values}，人工复核 {matched-values}）\n"
                   "以下记录只读，不含当时的手填、勾选、采纳或计划配置。"
                   "重新读取计划后，再打开此报告可按完整签名核对原应用字段。\n")
        return {"text": heading + "\n" + "\n".join(lines), "summary": heading, "rows": records}

    def _detail(self, body):
        action = body.get("action")
        if action == "salvage":
            return self._salvage()
        if action == "samples":
            if body.get("version") != self.version:
                raise ValueError(_CHANGED)
            return {"text": self.samples(self._selection(body, self._scope(body)))}
        if action == "prompt":
            return {"text": custom_prompt()}
        if action == "ledger":
            return {"batches": [{"id": row["id"], "at": row["at"], "undo": row.get("undo", "")}
                                for row in reversed(read_ledger())]}
        if action == "batch":
            batch, rows = self._batch(body.get("batch"))
            return {"text": _lines(self.batch_text(batch)), "changes": [self._change(c) for c in rows]}
        if action == "advanced":
            self.advanced.update({job["robotUuid"]: job.get("displayTaskName") or job["robotUuid"]
                                  for job in iter_executions()
                                  if job.get("isAdvancedTask") and job.get("robotUuid")})
            return {"advanced": [{"name": _display(name), "id": _display(uid)}
                                 for uid, name in self.advanced.items()]}
        raise ValueError("未知查询。")

    def _command(self, body, key_only):
        action = body.get("action")
        if self.writing:
            raise ValueError("正在写入回读，请稍后核对批次记录。")
        if action == "dismiss":
            if self.notice and self.notice["id"] == body.get("id"):
                self.notice = None
            if self.preview and self.preview["token"] == body.get("token"):
                self.preview = None
            return
        if action in ("clear", "stop"):
            self.clear_session() if action == "clear" else self.stop_step()
            return
        if key_only and action in ("connect", "plans", "history", "continue", "preview", "undo", "confirm"):
            raise ValueError("仅使用影刀 API Key 时无法访问计划，请在设置中开启配套插件连接。")
        if action == "connect":
            if self.browser_reading or self.retry_at or (self.busy and self.active_step != "history"):
                raise ValueError("请先停止当前步骤。")
            self.auto_renew = body.get("renew") is True
            self.connect_browser()
            return
        if action in ("check", "edit", "adopt", "undo-adopt", "history", "continue", "ai", "preview", "confirm"):
            if body.get("version") != self.version:
                raise ValueError(_CHANGED)
            visible = self._scope(body)
            fields = self._selection(body, visible)
            if action in ("check", "edit", "adopt", "undo-adopt"):
                self._draft(action, body, fields)
                return
        if not self.idle:
            raise ValueError("请等待当前步骤结束，或先停止。")
        if action in ("preview", "undo", "confirm") and not self.writable():
            raise ValueError("请手动连接影刀并重新读取计划后再试。")
        if action == "plans":
            self.load_plans()
        elif action in ("history", "continue"):
            valid = [f for f in fields if f.current is not None]
            if not self.inventory_valid or not valid:
                raise ValueError("请先读取计划并选择身份已核实的字段。")
            if action == "history":
                self.start_generation(valid)
            else:
                self.continue_analysis(valid, body.get("includeAI") is True)
        elif action == "formula":
            if not self.sample_scan or not self.sample_windows:
                raise ValueError("请先核对历史。")
            self.compute_formulas()
        elif action == "ai":
            valid = [f for f in fields if not f.incomplete and f.suggestion.value is not None]
            if not valid:
                raise ValueError("当前范围内没有有效公式，请先核对历史并计算。")
            self.analyze_fields(valid)
        elif action == "prompt":
            text = body.get("text")
            if not isinstance(text, str):
                raise ValueError("请填写正确的提示词。")
            save_prompt(text)
        elif action == "replay":
            self.replay_history()
        elif action == "preview":
            changes, omitted = self.preview_changes()
            self.stage(changes, omitted=omitted)
        elif action == "undo":
            self.request_undo(body)
        elif action == "confirm":
            self.confirm(body)
        else:
            raise ValueError("未知计划操作。")

    def _draft(self, action, body, fields):
        valid = [f for f in fields if f.current is not None]
        if not valid:
            raise ValueError("请选择身份已核实的字段。")
        if action == "check":
            if type(body.get("checked")) is not bool:
                raise ValueError("勾选状态无效。")
            for f in valid:
                f.checked, f.toggled = body["checked"], True
        elif action == "edit":
            text = body.get("text")
            if not isinstance(text, str):
                raise ValueError("请输入合法时长。")
            text = text.strip()
            if text:
                for f in valid:
                    desired_value(f.current, f.target, text)
            for f in valid:
                f.before_adoption = None
                f.text, f.source, f.edited = text, "手填", True
                f.checked, f.toggled = bool(text), True
        elif action == "adopt":
            picks = [(f, f.ai_value if f.ai_value is not None else f.suggestion.value)
                     for f in valid if self.can_adopt(f)]
            self.apply_adoptions([(f, v) for f, v in picks if v is not None and (
                body.get("aiOnly") is True and f.ai_value is not None or
                body.get("aiOnly") is not True and (not f.current.enabled or v > f.current.minutes))])
        else:
            if body.get("latest") is True:
                if len({f.plan_id for f in valid}) != 1:
                    raise ValueError("请选择同一计划。")
                self.undo_plan(valid[0].plan_id)
            else:
                self.undo_adoptions(valid)
        self.mark_review()

    def handle(self, route, body):
        if route not in ROUTES or not isinstance(body, dict):
            raise ValueError("请求格式错误。")
        with self.lock:
            if self.closed:
                raise ValueError("计划复核已结束。")
            self.activate()
            key_only = load_settings().get("yingdao_connection") == "key"
            if key_only and not self.writing and (self.cache.get() or self.read_token() or self.bridge or
                                                 self.browser_reading or self.waiting_step):
                self.clear_session()
            if route == "plan-detail":
                return self._detail(body)
            if route == "plan-command":
                try:
                    self._command(body, key_only)
                    if self.save_due and body.get("action") in ("edit", "check", "adopt", "undo-adopt", "confirm"):
                        saved = self.persist_review()
                        if not saved and body.get("action") != "confirm":
                            raise ValueError("变更仅保留在内存，未保存到本机。请检查数据目录后重新保存草稿。")
                finally:
                    self._wake()
            return self._projection(key_only, body.get("previous"))
