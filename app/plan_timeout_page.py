"""Qt controls for reviewing and applying plan timeout changes."""

from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from queue import Empty, Queue
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QMessageBox, QPushButton, QTabBar, QTextEdit, QToolButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from rpa_monitor.plan_browser_bridge import BrowserReadSession, BrowserUnavailable, PlanBrowserBridge, ReadBridge
from rpa_monitor.plan_timeout import ConsoleRateLimited, ConsoleReadError, ConsoleSession, ConsoleSessionCache, LoginExpired
from rpa_monitor.storage import read_json, record_diagnostic
from rpa_monitor.timeout_cache import EvidenceCache, custom_prompt, read_review, save_prompt, save_review
from rpa_monitor.timeout_batch import (
    Change, Target, Value, check_undo, config_hash, desired_value, execute_batch, read_ledger, read_value, undo_changes,
)
from rpa_monitor.timeout_suggestions import (
    CST, HistoryReadError, RequestBudget, RequestLimit, Sample, Stopped, Suggestion, analyze_formulas,
    calculate_formulas, collect_history, generate, history_budget, moment, new_history_scan, plan_fields, read_plans,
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


class PlanTimeoutPage(QWidget):
    def __init__(self, parent=None, *, cache=None):
        super().__init__(parent)
        self.cache = cache if cache is not None else ConsoleSessionCache()
        self.events = Queue()
        self.stop = Event()
        self.stop_write = Event()
        self.busy = self.writing = False
        self.bridge = None
        self.browser_inventory = self.browser_reading = False
        self.retry_at = self.retry_until = 0
        self.plans, self.fields, self.by_target = {}, {}, {}
        self.bases, self.plan_buttons = {}, {}
        self.undo_buttons = {}
        self.adoption_step = 0
        self.review_started = False
        self.last_review = {}
        self.failures = []
        self.rows = {}
        self.advanced = {}
        self.advanced_loaded = False
        self.dirty_display = True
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
        layout = QVBoxLayout(self)
        title = QLabel("计划超时建议")
        title.setObjectName("PageTitle")
        layout.addWidget(title)
        self.connection = QLabel("可直接点「1. 读取计划」，由 EgoLite 插件自动连接 · 写入需手动授权")
        self.connection.setWordWrap(True)
        layout.addWidget(self.connection)
        tools = QHBoxLayout()
        self.connect_button = self.button(tools, "手动连接", "仅在需要写入、撤回或手动连接时使用。先点此处，再在影刀页插件中点手动授权。", self.connect_browser)
        self.auto_renew = QCheckBox("手动连接后本轮可续期")
        self.auto_renew.setChecked(True)
        self.auto_renew.setToolTip("只影响手动授权。日常自动连接开关由 EgoLite 插件管理。手动授权续期仅限本轮原页只读核对。")
        tools.addWidget(self.auto_renew)
        self.clear_button = self.button(tools, "清除连接", "结束浏览器连接并清除哨兵内存中的登录状态。", self.clear_session)
        self.cancel_button = self.button(tools, "停止当前步骤", "停止后续查询、重连或分析，保留已读到的结果。", self.stop_step)
        self.prompt_button = self.button(tools, "AI 提示词", "保存每次超时分析追加的要求，留空可恢复默认。", self.edit_prompt)
        self.replay_button = self.button(tools, "离线历史回测", "对本地证据做回测，附已保存的历史 AI 复核。全程离线，不改动计划或拟写值。", self.replay_history)
        tools.addStretch()
        layout.addLayout(tools)
        steps = QHBoxLayout()
        self.refresh = self.button(steps, "1. 读取计划", "未手动授权时自动连接 EgoLite 插件，只读查询启用与停用计划。", self.load_plans)
        self.generate_button = self.button(steps, "2. 核对历史", "核对选中字段，未选中时核对当前标签的全部字段。中断后可继续。", self.generate_all)
        self.formula_button = self.button(steps, "3. 计算公式", "根据本轮已核对的样本计算，不访问影刀或模型。", self.compute_formulas)
        self.ai_button = self.button(steps, "4. AI 分析", "用已配置的模型分析选中或可见字段。相同样本、提示词和模型复用已有结果。", self.analyze_selected)
        self.continue_button = self.button(steps, "继续未完成项", "按选中行或当前可见字段补齐历史和公式。仅勾选右侧选项时继续 AI 分析，不写入影刀。", self.continue_analysis)
        self.include_ai = QCheckBox("接着做 AI 分析")
        self.include_ai.setToolTip("本次继续时向设置中的模型发送计划名、字段名、耗时样本和统计数据。默认只做本地计算。")
        steps.addWidget(self.include_ai)
        self.continue_ai = False
        steps.addStretch()
        layout.addLayout(steps)
        self.plan_label = QLabel("1. 读取计划：未开始")
        self.history_label = QLabel("2. 核对历史：未开始")
        self.formula_label = QLabel("3. 计算公式：未开始")
        self.ai_label = QLabel("4. AI 分析：未开始")
        for label in (self.plan_label, self.history_label, self.formula_label, self.ai_label):
            label.setWordWrap(True)
            layout.addWidget(label)
        self.activity_label = QLabel()
        self.activity_label.hide()
        layout.addWidget(self.activity_label)
        self.tabs = QTabBar()
        for name in ("已启用普通计划", "已停用普通计划", "高级任务"):
            self.tabs.addTab(name)
        self.tabs.setToolTip("普通计划按当前启用状态分类，高级任务仅展示。")
        for button in self.tabs.findChildren(QToolButton):
            button.setToolTip("滚动标签，查看其它计划分类。")
        self.tabs.currentChanged.connect(self.change_tab)
        layout.addWidget(self.tabs)
        self.search = QLineEdit(placeholderText="搜索计划、应用或字段")
        self.search.setClearButtonEnabled(True)
        self.search.setToolTip("搜索只过滤显示，保留隐藏字段的勾选。预览只包含目前可见的勾选项。")
        for button in self.search.findChildren(QToolButton):
            button.setToolTip("清空搜索并显示本标签的全部计划。")
        self.search.textChanged.connect(self.render)
        controls = QHBoxLayout()
        controls.addWidget(self.search, 1)
        self.field_filter = QComboBox()
        self.field_filter.addItems(["全部字段", "仅执行时间", "仅等待时间"])
        self.field_filter.setToolTip("只采纳和预览当前显示的字段，隐藏项保留原勾选。撤销采纳也只影响当前显示的字段。")
        self.field_filter.currentIndexChanged.connect(self.render)
        controls.addWidget(self.field_filter)
        self.result_filter = QComboBox()
        self.result_filter.addItems(["全部结果", "已有建议", "样本不足 / 无法建议", "历史或公式未完成", "AI 未完成", "AI 建议人工复核"])
        self.result_filter.setToolTip("按单个等待或执行字段的生成结果筛选，隐藏项仍保留勾选。")
        self.result_filter.currentIndexChanged.connect(self.render)
        controls.addWidget(self.result_filter)
        self.checked_label = QLabel()
        self.checked_label.setToolTip("显示当前标签、搜索和筛选范围内的勾选数，写入前还会排除无变化或未完成核对的项。")
        controls.addWidget(self.checked_label)
        self.clear_checks = self.button(controls, "取消可见勾选", "只取消当前显示的勾选，保留拟写值、建议和隐藏字段。", self.uncheck_visible)
        layout.addLayout(controls)
        self.tree = QTreeWidget()
        self.tree.setStyleSheet("QTreeWidget, QHeaderView::section {font-size: 15px;} "
                                "QHeaderView::section {padding: 8px 4px;}")
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.setHeaderLabels(["应用 / 字段", "当前", "公式", "AI 建议", "拟写值 / 来源",
                                   "样本", "状态 / 原因"])
        self.tree.setToolTip("勾选决定采纳与写入预览范围。选中行可编辑拟写值、撤销采纳或查看证据。")
        self.tree.setAlternatingRowColors(True)
        self.tree.itemChanged.connect(self.toggled)
        self.tree.itemSelectionChanged.connect(self.update_actions)
        self.tree.itemDoubleClicked.connect(lambda item, column: self.edit_fields() if column == 4 else self.show_samples())
        for column, width in enumerate((235, 108, 108, 100, 180, 100, 290)):
            self.tree.setColumnWidth(column, width)
        layout.addWidget(self.tree, 1)
        actions = QHBoxLayout()
        self.manual_button = self.button(actions, "编辑拟写值", "多选字段可批量输入分钟数；等待字段也可明确选「无」。", self.edit_fields)
        self.adopt_button = self.button(actions, "采纳 AI 建议", "仅将选中且勾选的字段改为 AI 建议值，跳过手填和已采纳项。", self.adopt)
        self.undo_selected = self.button(actions, "撤销所选采纳", "只恢复选中行采纳前的草稿，保留后续勾选操作。已写入的计划请用批次撤回。", self.undo_selected_adoptions)
        self.samples_button = self.button(actions, "样本明细", "显示所选字段的样本区间、记录和偏长提示。", self.show_samples)
        self.preview_button = self.button(actions, "预览写入", "预览当前标签和筛选内勾选的项目，二次确认后写入。", self.preview)
        self.ledger_button = self.button(actions, "写入批次 / 撤回", "查看本机写入记录，并可预览撤回指定的写入批次。", self.show_ledger)
        layout.addLayout(actions)
        self.poller = QTimer(self, interval=160)
        self.poller.timeout.connect(self.poll)
        self.poller.start()
        self.review_timer = QTimer(self, singleShot=True, interval=3000)
        self.review_timer.timeout.connect(self.persist_review)
        self.render()

    def button(self, row, title, hint, action):
        button = QPushButton(title)
        button.setToolTip(hint)
        button.clicked.connect(action)
        row.addWidget(button)
        return button

    def change_tab(self, index):
        if index == 2 and not self.advanced_loaded:
            self.advanced_loaded = True
            def read_advanced():
                rows = read_json("run_records.json", [], initialize=False)
                self.emit("advanced", {job["robotUuid"]: job.get("displayTaskName") or job["robotUuid"]
                                      for job in rows if job.get("isAdvancedTask") and job.get("robotUuid")})
            Thread(target=read_advanced, daemon=True).start()
        self.render()

    def activate(self):
        if self.review_started:
            return
        self.review_started = True
        from rpa_monitor.timeout_replay import saved_replay_review
        if snapshot := saved_replay_review():
            self.replay_button.setText("离线历史回测 / AI 复核记录")
            self.replay_button.setToolTip(snapshot.splitlines()[0] + "。只查看本地记录，无需连接，不改动任何计划。")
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
            self.connection.setText("当前为上次计划草稿 · 直接读取计划可自动连接，写入前须手动授权并刷新")
            fields = list(self.by_target.values())
            total = sum(map(len, self.fields.values()))
            self.plan_label.setText(f"1. 本地记录：{len(self.plans)} 个计划，{total} 个字段，{total - len(fields)} 个身份待核实")
            self.history_label.setText("2. 核对历史：读取计划后可继续上次进度")
            self.review_counts()
            if snapshot:
                self.ai_label.setText(self.ai_label.text() + "。另有" + snapshot.splitlines()[0])
            self.render()

    def review_counts(self):
        fields = list(self.by_target.values())
        ready = [f for f in fields if not f.incomplete and f.suggestion.value is not None]
        self.formula_label.setText(f"3. 计算公式：已有 {len(ready)} 项有效结果，"
                                   f"{sum(f.incomplete for f in fields)} 项历史或公式未完成")
        self.ai_label.setText(f"4. AI 分析：{sum(f.ai_value is not None for f in ready)} 项数值建议，"
                              f"{sum(self.matches(f, 5) for f in ready)} 项需人工复核，"
                              f"{sum(self.matches(f, 4) for f in ready)} 项未完成"
                              if ready else "4. AI 分析：当前草稿等待有效公式")

    def mark_review(self):
        if self.review_started and self.plans and not self.review_timer.isActive():
            self.review_timer.start()

    def persist_review(self):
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
            self.history_label.setText("本地复核缓存保存失败，请检查数据目录。")
            return False
        return True

    def replay_history(self):
        def worker(_):
            from rpa_monitor.timeout_replay import application_cache_summary, build_replay_report, saved_replay_review
            sections = (application_cache_summary(), build_replay_report(), saved_replay_review())
            self.emit("replay", "\n\n".join(filter(None, sections)))
        self.run(worker, step="replay", require_session=False)

    def edit_prompt(self):
        text, accept = QInputDialog.getMultiLineText(self, "AI 提示词",
            "每次超时分析都会附加以下要求。留空恢复默认。请勿填写密钥或口令。", custom_prompt())
        if accept:
            try:
                save_prompt(text)
            except (ValueError, OSError) as exc:
                QMessageBox.warning(self, "提示词未保存",
                                    str(exc) if isinstance(exc, ValueError) else "本地设置保存失败")

    def connect_browser(self, checked=False, *, allow_renewal=True):
        if not allow_renewal and (self.busy or self.waiting_step or self.resume_step or self.bridge):
            self.connection.setText("计划页正在核对或等待授权。请先完成本轮，或点击「停止当前步骤」。")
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
                "allowReadRenewal": allow_renewal and self.auto_renew.isChecked(),
            })
        except OSError:
            self.connection.setText("本地接收端口被占用，请关掉其他哨兵窗口后再试。")
            return
        self.deadline = monotonic() + 120
        self.connection.setText("两分钟内在影刀页面打开「哨兵计划查看」并点「手动授权给哨兵」。")
        self.update_actions()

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
            self.connection.setText("自动重连已停止，已完成的进度已保留")
        self.finish_read_access()

    def read_token(self):
        return self.read_cache.get() or self.cache.get()

    def wait_for_authorization(self, step):
        self.waiting_step = step
        self.inventory_valid = False
        self.cache.clear()
        self.read_cache.clear()
        if self.paired and self.unverified_renewals >= 2:
            self.close_bridge()
            self.connection.setText("更新两次授权仍未通过核验，进度已保留。请确认原企业的计划列表可读后重新连接。")
        elif self.paired and self.bridge.request_renewal():
            self.renewing = True
            self.deadline = monotonic() + 120
            self.connection.setText("正等待原影刀标签页更新授权 · 可在原标签页刷新计划列表，更新后自动继续")
        elif self.bridge is None or self.paired:
            self.connect_browser()

    def accept_connection(self, result):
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
            self.connection.setText("未取得可用的哨兵授权。请在影刀原标签页打开计划列表，再连接扩展。")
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
            self.connection.setText("已收到授权，正在重新核对计划访问范围")
        else:
            self.history_cache = {}
            self.sample_scan, self.sample_fields, self.sample_windows = None, {}, {}
            self.sample_complete = False
            mode = "本轮可自动重连" if self.paired else "单次连接"
            self.connection.setText(f"已收到授权 · {mode} · 请点击「1. 读取计划」验证访问权限")
            self.plan_label.setText("1. 读取计划：可开始")

    def clear_session(self):
        self.stop_step()
        self.cache.clear()
        self.history_cache = {}
        self.sample_scan, self.sample_fields, self.sample_windows = None, {}, {}
        self.sample_complete = False
        self.continuing = False
        self.inventory_valid = False
        self.connection.setText("影刀登录连接已清除")
        self.update_actions()

    def shutdown(self):
        if self.review_timer.isActive():
            self.review_timer.stop()
            self.persist_review()
        self.clear_session()
        self.stop_write.set()

    def poll(self):
        while True:
            try:
                kind, args = self.events.get_nowait()
            except Empty:
                break
            self.handle(kind, args)
        if self.bridge:
            result = self.bridge.result()
            if result is not None:
                self.accept_connection(result)
            elif monotonic() >= self.deadline and (not self.paired or self.renewing or not self.busy):
                was_paired = self.paired
                self.close_bridge()
                self.read_cache.clear()
                if self.waiting_step:
                    self.connection.setText("未收到更新的授权，进度已保留。点「连接影刀」并点扩展后自动继续")
                elif was_paired:
                    self.connection.setText("本轮自动重连已结束 · 可重新连接以开启下一轮")
                else:
                    self.connection.setText("两分钟内未收到扩展响应，请重新点击连接影刀")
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
                    self.connection.setText("核对范围已变化，请重新读取计划")
        if self.dirty_display:
            self.render()
        if self.busy:
            seconds = int(monotonic() - self.last_progress)
            self.activity_label.setText(f"距上次进展 {seconds} 秒" + (" · 等待响应，可停止后继续" if seconds >= 60 else ""))
        self.activity_label.setVisible(self.busy)
        self.update_actions()

    def emit(self, kind, *args):
        self.events.put((kind, args))

    def run(self, job, *, write=False, step="", require_session=True):
        if self.writing or self.busy or self.waiting_step or (self.bridge and not self.paired):
            return False
        reading = step in ("plans", "history") and not write
        token = self.read_token() if reading else self.cache.get()
        automatic = reading and not self.paired and (not token or (step == "history" and self.browser_inventory))
        if self.browser_inventory and (write or (require_session and not reading)):
            self.connection.setText("只读计划不可提交或撤回，请手动连接并重新读取。")
            return False
        if require_session and not token and not automatic:
            if reading and self.paired:
                self.wait_for_authorization(step)
                return False
            self.connection.setText("请先连接影刀控制台")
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
            self.connection.setText("EgoLite 自动连接中 · 仅读取计划与历史，可随时停止")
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
                              else "未收到插件响应，请在 EgoLite 中开启哨兵自动连接，已保留进度")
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
        self.update_actions()
        return True

    def load_plans(self):
        if self.busy or self.writing or self.waiting_step or (self.bridge and not self.paired):
            return
        if self.paired and self.inventory_valid:
            self.finish_read_access()
            if not self.cache.get():
                self.connection.setText("上轮只读授权已释放，请连接影刀开始新一轮")
                return
        if not self.read_token() and self.paired:
            self.wait_for_authorization("plans")
            return
        self.inventory_valid = False
        self.plan_label.setText("1. 读取计划：正在读取")
        def worker(session):
            plans, failures = read_plans(session, RequestBudget(self.stop),
                lambda n, total: self.emit("plan_progress", f"计划详情 {n}/{total}"),
                lambda text: self.emit("plan_progress", text))
            self.emit("plans", plans, failures)
        self.run(worker, step="plans")

    def handle(self, kind, args):
        self.last_progress = monotonic()
        if kind == "replay":
            QTimer.singleShot(0, lambda: self.details_dialog("本地历史回测 · 只读", args[0]))
        elif kind == "plans":
            if not self.stop.is_set():
                self.unverified_renewals = 0
                self.browser_inventory = self.browser_reading
                self.retry_until = 0
                self.apply_plans(*args)
                if self.browser_inventory:
                    self.connection.setText(self.connection.text() + " · EgoLite 只读")
        elif kind == "plan_progress":
            self.plan_label.setText("1. 读取计划：" + args[0])
        elif kind == "history":
            self.history_label.setText("2. 核对历史：" + args[0])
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
            self.history_label.setText(f"2. 核对历史：{state}，{len(self.sample_windows)} 项就绪，共 {total} 条字段样本")
            if scan.checkpoint_warning is True:
                self.history_label.setText(self.history_label.text() + " · 本地进度保存失败")
            for key, days in self.sample_windows.items():
                field = self.by_target[key]
                field.note = f"样本已核对：{len(scan.samples[key])} 条 / {days} 天，待计算公式"
                self.refresh_row(field)
            self.formula_label.setText("3. 计算公式：可开始")
            self.mark_review()
        elif kind == "ai_progress":
            self.ai_label.setText("4. AI 分析：" + args[0])
        elif kind == "advanced":
            self.advanced.update(args[0])
            self.dirty_display = True
        elif kind == "formula":
            self.apply_formula(*args)
        elif kind == "ai":
            key, value, note = args
            field = self.by_target.get(key)
            if field:
                field.ai_value, field.ai_note = value, note
                self.refresh_row(field)
                self.mark_review()
                if self.result_filter.currentIndex():
                    self.dirty_display = True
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
                self.step_status("未完成，已保留进度。请在 EgoLite 核实影刀登录后继续。")
                self.connection.setText("未能恢复只读连接，已停止本次重连")
            else:
                self.waiting_step = self.active_step
                self.retry_at = min(self.retry_until, now + (12 if kind == "browser_login" else 1))
                self.step_status("连接恢复后会自动核对计划并继续")
                self.connection.setText({
                    "browser_login": "请在 EgoLite 影刀页完成登录或验证，三分钟内自动接续",
                    "browser_offline": "正在重连 EgoLite，请确保浏览器运行且插件已开启",
                    "expired": "影刀连接已更新，正在自动核验计划范围",
                }[kind])
        elif kind == "expired":
            if self.active_step in ("history", "plans") and not self.writing:
                if not self.stop.is_set() and not self.resume_step:
                    self.step_status("哨兵请求未通过认证（401），更新授权后自动继续")
                    self.wait_for_authorization(self.active_step)
            else:
                self.clear_session()
                self.connection.setText("哨兵请求未通过认证（401），请重新连接并核实操作结果")
        elif kind == "history_reconnected":
            if not self.stop.is_set():
                self.inventory_valid = True
                self.unverified_renewals = 0
                self.connection.setText("已核对原计划，正在从上次进度继续")
        elif kind in ("stopped", "paused", "error"):
            if not self.resume_step:
                self.continuing = False
                self.finish_read_access()
            if kind == "error" and args[0]:
                self.connection.setText("本地账本或写入流程中断，请先查批次记录，再回读影刀。")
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
                    self.refresh_row(field)
            self.mark_review()
        elif kind == "batch":
            batch, expired = args
            self.inventory_valid = False
            if expired:
                self.handle("expired", ())
            self.write_summary(batch, expired)
        elif kind == "undo_preview":
            changes, skipped, batch_id = args
            QTimer.singleShot(0, lambda: self.confirm_batch(changes, undo=batch_id, skipped=skipped))
        elif kind == "finished":
            if args[0]:
                self.writing = False
                if self.cache.get() and not self.busy:
                    self.load_plans()
            else:
                done_step = self.active_step
                if self.browser_reading and not self.waiting_step and not self.resume_step:
                    if self.stop.is_set():
                        self.connection.setText("自动读取已停止，保留已有进度")
                    elif done_step == "history" and self.sample_complete:
                        self.connection.setText("历史核对完成 · EgoLite 只读连接已释放")
                    elif self.connection.text().startswith("EgoLite 自动连接中"):
                        self.connection.setText("自动读取已结束，请查看当前步骤的提示")
                self.browser_reading = False
                self.busy = False
                self.active_step = ""
                self.generation_keys.clear()
                if not self.waiting_step and not self.resume_step:
                    if done_step == "history" and self.sample_complete:
                        renewed = bool(self.read_cache.get())
                        self.finish_read_access()
                        if renewed:
                            self.connection.setText("历史核对完成 · 本轮只读授权已释放，提交前请重新连接并读取计划")
                    elif done_step == "plans" and self.paired:
                        self.deadline = monotonic() + 120
                        self.connection.setText(self.connection.text() + " · 两分钟内开始核对历史可自动重连")
                if done_step in ("plans", "ai") and self.review_timer.isActive():
                    self.review_timer.stop()
                    self.persist_review()
                if self.continuing and done_step == "history" and self.sample_complete and not self.stop.is_set():
                    self.compute_formulas()
                    self.finish_continuation()
                if not self.inventory_valid and self.cache.get() and self.connection.text().startswith("保存结束"):
                    self.load_plans()

    def step_status(self, text):
        label, name = {
            "plans": (self.plan_label, "1. 读取计划"),
            "ai": (self.ai_label, "4. AI 分析"),
            "replay": (self.connection, "离线历史回测"),
        }.get(self.active_step, (self.history_label, "2. 核对历史"))
        label.setText(f"{name}：{text}")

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
        self.plan_label.setText(f"1. 读取计划：完成，{len(plans)} 个计划，{len(failures)} 个待核实")
        self.history_label.setText("2. 核对历史：可开始")
        self.review_counts()
        self.connection.setText(f"影刀已连接 · 已核对 {len(plans)} 个普通计划 · {len(failures)} 个详情待核实")
        self.render()
        self.mark_review()

    def start_generation(self, fields, *, verify_login=False):
        if not fields or self.busy or (not self.inventory_valid and not verify_login):
            return
        verify_login = verify_login or self.browser_inventory or not (self.read_token() or self.paired)
        selected = {field.target: field.name for field in fields if field.target and field.current is not None}
        if not selected:
            return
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
            self.refresh_row(field)
        self.history_label.setText("2. 核对历史：" + ("正在启动" if reset else "继续上次进度"))
        self.formula_label.setText("3. 计算公式：等待本轮样本")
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

    def continue_analysis(self):
        if self.busy or self.writing or not self.inventory_valid or self.waiting_step:
            return
        fields = [f for f in self.selected() or self.visible_fields() if f.current is not None]
        self.continue_ai = self.include_ai.isChecked()
        self.include_ai.setChecked(False)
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
            self.ai_label.setText(f"4. AI 分析：本次仅核对历史和公式，已有 {len(valid)} 项有效公式，可单独分析")
        else:
            self.ai_label.setText("4. AI 分析：没有可分析的公式，请查看样本明细")

    def generate_all(self):
        self.continuing = False
        enabled = self.tabs.currentIndex() == 0
        self.start_generation(self.selected() or [field for uid, group in self.fields.items()
                              if self.plans[uid]["enabled"] == enabled for field in group])

    def compute_formulas(self):
        if not self.sample_windows or self.busy or self.writing:
            return
        ready = calculate_formulas(self.sample_scan, self.sample_windows,
                                   lambda _, key, result, auto: self.apply_formula(key, result, auto), auto=True)
        count = sum(result.value is not None for result in ready.values())
        self.formula_label.setText(f"3. 计算公式：完成，有效 {count} 项，无法计算 {len(ready) - count} 项")
        self.ai_label.setText("4. AI 分析：可开始" if count else "4. AI 分析：没有可分析的公式")
        if self.review_started:
            self.review_timer.stop()
            if self.persist_review() and self.sample_complete:
                self.sample_scan.finish_checkpoint()
        self.update_actions()

    def analyze_selected(self):
        self.analyze_fields(self.analyzable_fields())

    def analyze_fields(self, valid):
        if not valid or self.busy or self.writing:
            return
        names = {field.target: field.name for field in valid}
        results = {field.target: field.suggestion for field in valid}
        plans = dict(self.plans)
        for field in valid:
            field.ai_note = "等待分析"
            self.refresh_row(field)
        self.generation_keys = set(results)
        self.ai_label.setText("4. AI 分析：正在启动")
        self.run(lambda _: analyze_formulas(plans, names, results, self.stop, self.emit, disk=EvidenceCache()),
                 step="ai", require_session=False)

    def visible_fields(self):
        return [field for field in self.by_target.values() if id(field) in self.rows]

    def analyzable_fields(self):
        return [field for field in (self.selected() or self.visible_fields())
                if not field.incomplete and field.suggestion.value is not None]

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
        self.refresh_row(field)
        self.mark_review()
        if self.result_filter.currentIndex():
            self.dirty_display = True

    def update_actions(self):
        connected = bool(self.read_token() or self.paired) and not self.waiting_step
        ordinary = self.tabs.currentIndex() < 2
        pairing = self.bridge is not None and not self.paired
        idle = not self.busy and not self.writing and not self.waiting_step and not pairing
        self.auto_renew.setEnabled(not self.bridge and not self.busy and not self.writing)
        self.connect_button.setEnabled(not self.writing and not self.browser_reading and not self.retry_at and (not self.busy or self.active_step == "history"))
        self.connect_button.setText("更新手动授权" if connected else "手动连接")
        self.clear_button.setEnabled(not self.writing)
        self.refresh.setEnabled(idle)
        self.generate_button.setEnabled(ordinary and idle and self.inventory_valid)
        self.replay_button.setEnabled(idle)
        self.continue_button.setEnabled(ordinary and idle and self.inventory_valid and bool(self.rows))
        self.include_ai.setEnabled(self.continue_button.isEnabled())
        self.formula_button.setEnabled(ordinary and idle and bool(self.sample_windows) and self.sample_scan is not None)
        self.cancel_button.setEnabled(bool(self.bridge or self.waiting_step) or (self.busy and not self.stop.is_set()))
        self.manual_button.setEnabled(ordinary and not self.writing)
        self.ai_button.setEnabled(ordinary and idle and bool(self.analyzable_fields()))
        selected = self.selected() if ordinary else []
        self.adopt_button.setEnabled(not self.writing and any(
            self.can_adopt(f) and f.ai_value is not None for f in selected))
        self.undo_selected.setEnabled(not self.writing and any(f.before_adoption for f in selected))
        for control in (self.field_filter, self.checked_label, self.clear_checks):
            control.setVisible(ordinary)
        checked = [f for f in self.visible_fields() if f.checked]
        runs = sum(bool(f.target.app_id) for f in checked)
        self.checked_label.setText(f"已勾选  执行 {runs} · 等待 {len(checked) - runs}")
        self.clear_checks.setEnabled(bool(checked) and not self.writing)
        self.samples_button.setVisible(ordinary)
        self.preview_button.setVisible(ordinary)
        for button in (self.manual_button, self.ai_button, self.adopt_button, self.undo_selected):
            button.setVisible(ordinary)
        self.preview_button.setEnabled(bool(ordinary and self.cache.get() and not self.browser_inventory and self.inventory_valid and idle))
        self.ledger_button.setEnabled(idle)
        self.result_filter.setVisible(ordinary)
        for uid, button in self.plan_buttons.items():
            button.setEnabled(not self.writing and bool(self.plan_picks(uid)))
            self.undo_buttons[uid].setEnabled(not self.writing and any(
                f.before_adoption and id(f) in self.rows for f in self.fields[uid]))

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
            self.refresh_row(field)
        self.mark_review()
        self.update_actions()

    def undo_plan(self, uid):
        visible = [f for f in self.fields[uid] if f.before_adoption and id(f) in self.rows]
        if visible:
            step = max(f.before_adoption.step for f in visible)
            self.undo_adoptions([f for f in visible if f.before_adoption.step == step])

    def undo_selected_adoptions(self):
        self.undo_adoptions(self.selected())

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
            self.refresh_row(field)
        self.mark_review()
        self.update_actions()

    def uncheck_visible(self):
        if self.writing:
            return
        for field in self.visible_fields():
            if field.checked:
                field.checked, field.toggled = False, True
                self.refresh_row(field)
        self.mark_review()
        self.update_actions()

    def render(self, *_):
        self.tree.blockSignals(True)
        self.tree.clear()
        self.rows.clear()
        self.plan_buttons.clear()
        self.undo_buttons.clear()
        kind = self.field_filter.currentIndex()
        text = self.search.text().strip().casefold()
        category = self.result_filter.currentIndex()
        tab = self.tabs.currentIndex()
        if tab == 2:
            QTreeWidgetItem(self.tree, ["已观察到的高级任务", "", "", "", "", "",
                                        "范围为本机和本页已读取的执行记录；只读"])
            for uid, name in sorted(self.advanced.items(), key=lambda item: item[1]):
                if text in f"{name} {uid}".casefold():
                    QTreeWidgetItem(self.tree, [name, "", "", "", "", "", uid])
        else:
            for uid, plan in sorted(self.plans.items(), key=lambda item: item[1]["name"]):
                if plan["enabled"] != (tab == 0):
                    continue
                group = [field for field in self.fields[uid]
                         if text in f"{plan['name']} {field.name}".casefold()
                         and (not kind or field.execution == (kind == 1))
                         and self.matches(field, category)]
                if not group:
                    continue
                parent = QTreeWidgetItem(self.tree, [plan["name"]])
                parent.setFlags(Qt.ItemIsEnabled)
                parent.setExpanded(True)
                parent.setSizeHint(0, QSize(0, 46))
                font = parent.font(0)
                font.setBold(True)
                parent.setFont(0, font)
                adopt = QPushButton("一键采纳")
                adopt.setToolTip("只采纳本计划可见且勾选的上调建议。优先用 AI 值，跳过手填和已采纳项。不会自动写入。")
                adopt.clicked.connect(lambda _, plan_id=uid: self.adopt_plan(plan_id))
                self.plan_buttons[uid] = adopt
                self.tree.setItemWidget(parent, 1, adopt)
                undo = QPushButton("撤销采纳")
                undo.setToolTip("恢复本计划可见字段最近一次采纳前的拟写值，不改变勾选。旧版无快照时恢复公式并取消勾选。不会改动影刀。")
                undo.clicked.connect(lambda _, plan_id=uid: self.undo_plan(plan_id))
                self.undo_buttons[uid] = undo
                self.tree.setItemWidget(parent, 2, undo)
                for field in group:
                    item = QTreeWidgetItem(parent, [field.name])
                    item.setSizeHint(0, QSize(0, 38))
                    self.rows[id(field)] = item
                    item.setData(0, Qt.UserRole, field)
                    if field.current is not None:
                        item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                    else:
                        item.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                    self.refresh_row(field)
            for raw, enabled in self.failures:
                name = raw.get("name") or raw["uuid"]
                if category in (0, 3) and enabled == (tab == 0) and text in name.casefold():
                    QTreeWidgetItem(self.tree, [name, "", "", "", "", "", "计划详情待核实"])
        self.tree.blockSignals(False)
        self.dirty_display = False
        self.update_actions()

    def refresh_row(self, field):
        row = self.rows.get(id(field))
        if not row:
            return
        blocked = self.tree.blockSignals(True)
        suggestion = field.suggestion
        pretty_ai = f"{field.ai_value} 分钟" if field.ai_value is not None else ("查看理由" if field.ai_note else "—")
        if field.current is not None:
            row.setCheckState(0, Qt.Checked if field.checked else Qt.Unchecked)
        source = field.source
        if field.before_adoption and not field.before_adoption.step:
            source = "旧版已采纳"
        columns = (field.current.label() if field.current else "—",
                   f"{suggestion.value} 分钟" if suggestion and suggestion.value is not None else "—",
                   pretty_ai, f"{field.text} · {source}" if field.text else "—",
                   f"{len(suggestion.samples)} 条 / {suggestion.days} 天" if suggestion else "—",
                   " · ".join(filter(None, (field.note, field.ai_note))))
        for index, value in enumerate(columns, 1):
            row.setText(index, value)
            row.setToolTip(index, field.ai_note if index == 3 and field.ai_note else value)
        self.tree.blockSignals(blocked)

    def toggled(self, item, column):
        field = item.data(0, Qt.UserRole)
        if column == 0 and field and field.current is not None:
            field.checked = item.checkState(0) == Qt.Checked
            field.toggled = True
            self.mark_review()
            self.update_actions()

    def selected(self):
        return [field for item in self.tree.selectedItems() if (field := item.data(0, Qt.UserRole))]

    def edit_fields(self):
        fields = [field for field in self.selected() if field.current is not None]
        if self.writing or not fields:
            return
        allow_none = all(not field.target.app_id for field in fields)
        if allow_none:
            choice, accepted = QInputDialog.getItem(self, "编辑等待超时", "写入方式",
                 ["填写整分钟", "无（不限制等待）", "清空拟写值"], 0, False)
            if not accepted:
                return
        else:
            choice = "填写整分钟"
        text = ""
        if choice == "无（不限制等待）":
            text = "无"
        elif choice == "填写整分钟":
            text, accepted = QInputDialog.getText(self, "编辑拟写值", "整分钟（1–15840），留空可清除拟写值")
            if not accepted:
                return
            text = text.strip()
        try:
            if text:
                for field in fields:
                    desired_value(field.current, field.target, text)
        except ValueError as exc:
            QMessageBox.warning(self, "时长无效", str(exc))
            return
        for field in fields:
            field.before_adoption = None
            field.text, field.source, field.edited = text, "手填", True
            if not text:
                field.checked = False
            self.refresh_row(field)
        self.mark_review()
        self.update_actions()

    def adopt(self):
        self.apply_adoptions([(f, f.ai_value) for f in self.selected()
                              if self.can_adopt(f) and f.ai_value is not None])

    def show_samples(self):
        fields = self.selected()
        if not fields:
            return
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
        self.details_dialog("样本与分析明细", "\n".join(out))

    def details_dialog(self, title, text, *, confirm=""):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(830, 510)
        box = QVBoxLayout(dialog)
        view = QTextEdit(readOnly=True)
        view.setPlainText(text)
        view.setToolTip("可选中和复制明细。")
        box.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setToolTip("关闭此窗口。")
        if confirm:
            accept = buttons.addButton(confirm, QDialogButtonBox.AcceptRole)
            accept.setToolTip("先选择本批需要撤回的字段，不会直接写入。" if confirm == "选择撤回字段" else "确认按明细执行，提交前会再次读取计划核对。")
            accept.setAutoDefault(False)
            buttons.button(QDialogButtonBox.Close).setDefault(True)
            buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        box.addWidget(buttons)
        return dialog.exec() == QDialog.Accepted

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

    def preview(self):
        if self.busy or self.writing or not self.inventory_valid or self.browser_inventory:
            return
        changes, omitted = self.preview_changes()
        self.confirm_batch(changes, omitted=omitted)

    def confirm_batch(self, changes, *, omitted=0, undo="", skipped=()):
        if not changes:
            if skipped:
                self.details_dialog("没有可撤回的变更", "\n".join(skipped))
                return
            QMessageBox.information(self, "没有可提交的变更",
                f"已排除不可见或未完成核对的 {omitted} 项。仅提交勾选且值有变化的字段。")
            return
        lines = [f"涉及 {len({row.target.plan_id for row in changes})} 个计划，{len(changes)} 项。",
                 f"已排除不可见或未完成核对的 {omitted} 项。",
                 "系统会读最新设置后逐计划提交和回读。最后一次读取与提交之间仍可能有并发变更。", ""]
        lines.extend(f"{row.plan_name}  [{row.target.plan_id}]\n  {row.field_name}："
                     f"{row.before.label()} → {row.after.label()}（{row.source}）" for row in changes)
        if skipped:
            lines.extend(["", f"已排除 {len(skipped)} 项：", *skipped])
        if self.details_dialog("撤回预览" if undo else "写入预览", "\n".join(lines),
                               confirm="确认撤回" if undo else "确认写入"):
            if not undo:
                for row in changes:
                    field = self.by_target.get(row.target)
                    if field:
                        field.text = str(row.after.minutes) if row.after.enabled else "无"
                        field.before_adoption = None
                        field.source, field.edited = row.source, True
                        self.refresh_row(field)
                self.mark_review()
            def worker(session):
                result = execute_batch(session, changes, undo=undo, stop=self.stop_write,
                    report=lambda row: self.emit("history", f"写入回读：{row['name']} · {row['status']}"))
                self.emit("batch", *result)
            self.run(worker, write=True)

    def write_summary(self, batch, expired=False):
        counts = Counter(row["status"] for row in batch["plans"])
        summary = " · ".join(f"{key} {count}" for key, count in counts.items())
        self.connection.setText(("哨兵授权未通过，请重新连接 · " if expired else "保存结束 · ") + summary)
        if not self.stop_write.is_set():
            QTimer.singleShot(0, lambda: self.details_dialog("批次结果", self.batch_text(batch)))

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

    def select_undo_fields(self, changes):
        dialog = QDialog(self)
        dialog.setWindowTitle("选择撤回字段")
        dialog.resize(850, 510)
        layout = QVBoxLayout(dialog)
        tools = QHBoxLayout()
        layout.addLayout(tools)
        label = QLabel()
        tools.addWidget(label)
        tools.addStretch()
        tree = QTreeWidget()
        tree.setToolTip("勾选要恢复的字段，下一步会先只读核对，最终确认后才写入。")
        tree.setHeaderLabels(["计划", "字段", "本批写入", "恢复到"])
        tree.setRootIsDecorated(False)
        tree.setAlternatingRowColors(True)
        layout.addWidget(tree)
        rows = []
        for change in changes:
            row = QTreeWidgetItem(tree, [change.plan_name, change.field_name,
                                         change.before.label(), change.after.label()])
            row.setCheckState(0, Qt.Unchecked)
            row.setToolTip(0, f"{change.plan_name} · {change.target.plan_id}")
            row.setToolTip(1, change.field_name)
            row.setSizeHint(0, QSize(0, 34))
            rows.append((row, change))
        for col, width in enumerate((300, 250, 125)):
            tree.setColumnWidth(col, width)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        cancel = buttons.button(QDialogButtonBox.Cancel)
        cancel.setText("取消")
        cancel.setToolTip("关闭窗口，不读取或改动影刀计划。")
        confirm = buttons.addButton("核对并预览", QDialogButtonBox.AcceptRole)
        confirm.setToolTip("只读核对所勾选字段，已变更的项将跳过，预览后仍需确认。")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        def checked():
            return [change for row, change in rows if row.checkState(0) == Qt.Checked]

        def refresh():
            count = len(checked())
            label.setText(f"已选 {count} / {len(rows)} 项")
            confirm.setEnabled(bool(count))

        def select(kind):
            tree.blockSignals(True)
            for row, change in rows:
                include = kind == "全部" or kind == ("仅执行" if change.target.app_id else "仅等待")
                row.setCheckState(0, Qt.Checked if include else Qt.Unchecked)
            tree.blockSignals(False)
            refresh()

        for kind in ("仅执行", "仅等待", "全部", "清空"):
            self.button(tools, kind, f"重新选择本批可撤回字段（{kind}），不会直接写入。",
                        lambda _, key=kind: select(key))
        tree.itemChanged.connect(refresh)
        refresh()
        return checked() if dialog.exec() == QDialog.Accepted else []

    def show_ledger(self):
        try:
            batches = read_ledger()
        except (OSError, ValueError):
            QMessageBox.warning(self, "无法读取批次", "本地批次账本不可用，请核对数据目录。")
            return
        if not batches:
            QMessageBox.information(self, "写入批次", "本机没有计划超时写入记录。只采纳了建议时，请用计划行的「撤销采纳」。")
            return
        batches = list(reversed(batches))
        labels = [f"{row['at']} · {'撤回' if row.get('undo') else '写入'} · {row['id']}" for row in batches]
        chosen, accepted = QInputDialog.getItem(self, "写入批次", "选择一个批次", labels, 0, False)
        if accepted:
            index = labels.index(chosen)
            batch = batches[index]
            changes = undo_changes(batch, later=batches[:index])
            text = self.batch_text(batch)
            hint = ""
            if not changes:
                text += "\n没有可撤回字段。只允许撤回已确认且没有后续写入、撤回或待核实记录的字段。"
            elif not self.cache.get() or self.browser_inventory or not self.inventory_valid:
                text += "\n请先在计划页手动连接影刀并重新读取计划，再选择撤回字段。"
            else:
                hint = "选择撤回字段"
                text += f"\n本批可核对 {len(changes)} 个字段，当前值有变化的会跳过。"
            if self.details_dialog("批次详情", text, confirm=hint) and hint:
                selected = self.select_undo_fields(changes)
                if not selected:
                    return
                def worker(session):
                    kept, skipped = check_undo(session, selected, RequestBudget(self.stop))
                    self.emit("undo_preview", kept, skipped, batch["id"])
                self.run(worker)
