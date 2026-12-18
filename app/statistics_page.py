"""Statistics presentation; all calculation and cache operations live in the backend."""
import calendar
import json
from datetime import date, timedelta

from PySide6.QtCore import QDate, Qt, QEvent, QPoint
from PySide6.QtGui import QColor, QPainter, QCursor
from PySide6.QtCharts import (QChart, QChartView, QLineSeries, QScatterSeries,
    QValueAxis, QCategoryAxis, QBarCategoryAxis, QHorizontalBarSeries, QBarSet)
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QAbstractButton, QLineEdit,
    QComboBox, QDateEdit, QCheckBox, QTableWidget, QTableWidgetItem, QHeaderView, QMessageBox,
    QSpinBox, QListWidget, QListWidgetItem, QScrollArea, QStackedWidget, QToolTip, QStyledItemDelegate)


def button(label, tip, callback):
    widget = QPushButton(label); widget.setToolTip(tip); widget.clicked.connect(callback)
    return widget


def child_tooltips(page):
    # Qt creates internal calendar, spin and table controls; inherit the nearest
    # explained parent so keyboard/date controls have the same scope description.
    for widget in page.findChildren(QWidget):
        if not isinstance(widget, (QAbstractButton, QLineEdit)) or widget.toolTip(): continue
        parent = widget.parentWidget()
        while parent and not parent.toolTip(): parent = parent.parentWidget()
        widget.setToolTip(parent.toolTip() if parent else "操作当前统计页面的日期或显示选择，不修改运行记录。")


class MonthPicker(QWidget):
    """A genuine year/month selector with no misleading day selection."""
    def __init__(self, parent=None):
        super().__init__(parent)
        bar = QHBoxLayout(self); bar.setContentsMargins(0, 0, 0, 0)
        self.year = QSpinBox(); self.year.setRange(2000, 2100)
        self.year.setSuffix(" 年"); self.year.setToolTip("选择完整自然月所属年份。")
        self.month = QComboBox()
        for value in range(1, 13): self.month.addItem(f"{value} 月", value)
        self.month.setToolTip("直接选择完整月份，不需要选择某一天。")
        bar.addWidget(self.year); bar.addWidget(self.month)
        self.setDate(QDate.currentDate())

    def date(self): return QDate(self.year.value(), self.month.currentData(), 1)

    def setDate(self, value):
        self.year.setValue(value.year()); self.month.setCurrentIndex(value.month() - 1)


class WeekPicker(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        bar = QHBoxLayout(self); bar.setContentsMargins(0, 0, 0, 0)
        self.year = QSpinBox(); self.year.setRange(2000, 2100); self.year.setSuffix(" 年")
        self.year.setToolTip("选择ISO周所属年份，周从周一开始；跨年周显示实际起止日期。")
        self.week = QComboBox(); self.week.setMinimumContentsLength(30)
        self.week.setToolTip("直接选择第几周，列表同时显示周一至周日的完整日期区间。")
        bar.addWidget(self.year); bar.addWidget(self.week)
        self.year.valueChanged.connect(self.populate)
        self.setDate(QDate.currentDate())

    def populate(self):
        previous = self.week.currentData() or 1; self.week.clear()
        year = self.year.value()
        for number in range(1, date(year, 12, 28).isocalendar().week + 1):
            start = date.fromisocalendar(year, number, 1); end = start + timedelta(days=6)
            self.week.addItem(f'第 {number:02d} 周  {start:%Y-%m-%d} 至 {end:%Y-%m-%d}', number)
        self.week.setCurrentIndex(min(previous - 1, self.week.count() - 1))

    def setDate(self, value):
        year, week, _ = value.toPython().isocalendar()
        self.year.setValue(year); self.populate(); self.week.setCurrentIndex(week - 1)

    def bounds(self):
        start = date.fromisocalendar(self.year.value(), self.week.currentData(), 1)
        return start, start + timedelta(days=6)


class RpaSelector(QWidget):
    def __init__(self):
        super().__init__(); self.selected = set(); self.rebuilding = False
        layout = QVBoxLayout(self); layout.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout(); layout.addLayout(bar)
        self.search = QLineEdit(); self.search.setPlaceholderText("输入RPA关键词搜索，勾选下方任务（支持多选）")
        self.search.setClearButtonEnabled(True)
        self.search.setToolTip("输入关键词筛选候选列表，不改变已经勾选的RPA；支持连续搜索并添加多项选择。")
        bar.addWidget(self.search, 1)
        bar.addWidget(button("勾选搜索结果", "把当前搜索可见的RPA加入选择，保留其他关键词下已选任务。", self.select_visible))
        bar.addWidget(button("清空选择", "取消所有勾选，恢复统计全部RPA；只清空搜索文字不会清空勾选。", self.clear_selection))
        self.list = QListWidget(); self.list.setMinimumHeight(115); self.list.setMaximumHeight(150)
        self.list.setToolTip("勾选一个或多个RPA；搜索隐藏的已选项仍然保留。没有勾选项时统计全部RPA。")
        layout.addWidget(self.list)
        self.hint = QLabel(); self.hint.setWordWrap(True); layout.addWidget(self.hint)
        self.search.textChanged.connect(self.filter_items); self.list.itemChanged.connect(self.item_changed)
        self.update_hint()

    def set_names(self, names):
        self.rebuilding = True; self.list.clear()
        for name in sorted(set(names) | self.selected):
            item = QListWidgetItem(name); item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if name in self.selected else Qt.Unchecked)
            item.setToolTip(name); self.list.addItem(item)
        self.rebuilding = False; self.filter_items(); self.update_hint()

    def filter_items(self):
        keyword = self.search.text().strip().casefold()
        for i in range(self.list.count()):
            item = self.list.item(i); item.setHidden(keyword not in item.text().casefold())

    def item_changed(self, item):
        if self.rebuilding: return
        if item.checkState() == Qt.Checked: self.selected.add(item.text())
        else: self.selected.discard(item.text())
        self.update_hint()

    def select_visible(self):
        for i in range(self.list.count()):
            item = self.list.item(i)
            if not item.isHidden(): item.setCheckState(Qt.Checked)

    def clear_selection(self):
        self.selected.clear()
        for i in range(self.list.count()): self.list.item(i).setCheckState(Qt.Unchecked)
        self.update_hint()

    def update_hint(self):
        names = sorted(self.selected)
        self.hint.setText(f'已选 {len(names)} 个RPA：' + '、'.join(names[:5]) + (" 等（悬停查看全部）" if len(names) > 5 else "") if names else "当前范围：全部RPA（未勾选任务；搜索文字仅筛选候选）")
        self.hint.setToolTip('、'.join(names) if names else "没有勾选任务时统计全部RPA。")

    def values(self): return sorted(self.selected)


class StatisticsChartView(QChartView):
    """Data hover owns the tooltip; Qt's delayed generic tooltip cannot replace it."""
    def event(self, event):
        if event.type() == QEvent.ToolTip: return True
        return super().event(event)

    def viewportEvent(self, event):
        if event.type() == QEvent.ToolTip: return True
        return super().viewportEvent(event)


class HeatmapDelegate(QStyledItemDelegate):
    """Keep heat colors visible even under the application's table stylesheet."""
    def paint(self, painter, option, index):
        background = index.data(Qt.BackgroundRole)
        if background is None:
            super().paint(painter, option, index); return
        painter.save(); painter.fillRect(option.rect, background)
        painter.setFont(option.font); painter.setPen(index.data(Qt.ForegroundRole).color())
        painter.drawText(option.rect, Qt.AlignCenter, str(index.data(Qt.DisplayRole) or "")); painter.restore()


class StatisticsPage(QWidget):
    def __init__(self, host):
        super().__init__(); self.host = host; self.loading = False; self.calendar_revision = 0; self.visual_payload = {}
        outer = QVBoxLayout(self); outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(); scroll.setWidgetResizable(True); outer.addWidget(scroll)
        content = QWidget(); scroll.setWidget(content)
        layout = QVBoxLayout(content); layout.setContentsMargins(24, 20, 24, 20)
        title = QLabel("运行统计"); title.setStyleSheet("font-size:24px;font-weight:700"); layout.addWidget(title)
        cards = QHBoxLayout(); layout.addLayout(cards)
        self.today_rate = QLabel("—"); self.today_total = QLabel("—")
        for title_text, value in (("今日运行成功率", self.today_rate), ("今日运行数", self.today_total)):
            card = QWidget(); card.setStyleSheet("background:#eff6ff;border-radius:10px;")
            card_layout = QVBoxLayout(card); card_layout.addWidget(QLabel(title_text))
            value.setStyleSheet("font-size:30px;font-weight:700;color:#1d4ed8;"); card_layout.addWidget(value); cards.addWidget(card)
        self.today_hint = QLabel("北京时间当天 · 沿用所选RPA和统计口径 · 点击计算统计更新")
        self.today_hint.setWordWrap(True); layout.addWidget(self.today_hint)
        bar = QHBoxLayout(); layout.addLayout(bar)
        self.mode = QComboBox(); self.mode.addItems(["月度", "周度", "自定义区间"])
        self.mode.setToolTip("月度直接选择年月；周度直接选择年和周区间；自定义选择首尾日期及RPA。")
        self.start = QDateEdit(QDate.currentDate()); self.end = QDateEdit(QDate.currentDate())
        for widget in (self.start, self.end):
            widget.setCalendarPopup(True); widget.setDisplayFormat("yyyy-MM-dd")
            widget.setToolTip("选择统计日期；开始和结束日期均包含在区间内。")
        self.month_picker = MonthPicker(); self.week_picker = WeekPicker()
        self.periods = QStackedWidget(); self.periods.addWidget(self.month_picker); self.periods.addWidget(self.week_picker)
        custom = QWidget(); custom_bar = QHBoxLayout(custom); custom_bar.setContentsMargins(0, 0, 0, 0)
        custom_bar.addWidget(self.start); custom_bar.addWidget(QLabel("至")); custom_bar.addWidget(self.end)
        self.periods.addWidget(custom)
        bar.addWidget(self.mode); bar.addWidget(self.periods, 1)
        self.rpa = RpaSelector()
        rpa_bar = QHBoxLayout(); layout.addLayout(rpa_bar)
        rpa_bar.addWidget(QLabel("RPA搜索与多选"))
        self.refresh = button("计算统计", "读取全部本地运行记录重新计算，不受看板已加载范围限制；不访问影刀。", self.reload)
        rpa_bar.addWidget(self.refresh)
        layout.addWidget(self.rpa)
        self.summary = QLabel("请选择日期并计算统计"); self.summary.setWordWrap(True); layout.addWidget(self.summary)
        self.info = QLabel(); self.info.setWordWrap(True); layout.addWidget(self.info)
        trend_bar = QHBoxLayout(); trend_bar.addWidget(QLabel("成功率变化"))
        self.trend_mode = QComboBox()
        for text, key in (("按天", "day"), ("按周", "week"), ("按月", "month")): self.trend_mode.addItem(text, key)
        self.trend_mode.setToolTip("在已计算的日期区间内按日、ISO周或自然月合并执行样本；首尾周/月可为部分区间，无分母的时段保留断点。")
        trend_bar.addWidget(self.trend_mode); trend_bar.addStretch()
        self.trend_chart = self.chart_view("成功率趋势；悬停数据点查看区间、成功次数、失败次数和分母。")
        rank_bar = QHBoxLayout(); layout.addLayout(rank_bar); rank_bar.addWidget(QLabel("失败RPA排行 · 图表前20名，明细保留曾失败及已恢复RPA"))
        self.rank_mode = QComboBox(); self.rank_mode.addItem("失败率从高到低", "rate"); self.rank_mode.addItem("失败次数从高到低", "count")
        self.rank_mode.setToolTip("只展示当前口径和日期范围内有失败的RPA；失败率=失败数÷成功与失败合计。次数和比率均在表格中显示。")
        rank_bar.addWidget(self.rank_mode); rank_bar.addStretch()
        self.rank_chart = self.chart_view("失败排行；悬停柱条查看完整RPA名、失败次数、失败率和统计分母。")
        layout.addWidget(self.rank_chart)
        self.table = QTableWidget(0, 9); self.table.setHorizontalHeaderLabels(["RPA / 计划", "样本数", "成功", "失败", "未计入分母", "成功率", "失败率", "曾失败执行", "已恢复执行"])
        self.table.setEditTriggers(QTableWidget.NoEditTriggers); self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Interactive)
        self.table.setColumnWidth(0, 420)
        self.table.setToolTip("展示当前口径有失败或曾失败的RPA；曾失败执行按jobUuid去重，已恢复是其中已有明确成功证据的执行，不额外增加成功率分母。最终结果模式下历史失败仍保留，失败列按最终结果显示。")
        self.table.setMinimumHeight(180); layout.addWidget(self.table, 1)
        layout.addLayout(trend_bar)
        self.trend_scroll = QScrollArea(); self.trend_scroll.setWidgetResizable(True)
        self.trend_scroll.setMinimumHeight(340); self.trend_scroll.setWidget(self.trend_chart)
        layout.addWidget(self.trend_scroll)
        calendar_bar = QHBoxLayout(); layout.addLayout(calendar_bar)
        calendar_bar.addWidget(QLabel("每日失败数 · 月历热力图"))
        self.calendar_month = MonthPicker()
        self.calendar_month.setToolTip("选择月历月份；月历独立统计整月，沿用当前RPA选择及统计口径。")
        calendar_bar.addWidget(self.calendar_month)
        calendar_bar.addWidget(button("刷新月历", "读取整月记录，显示每天失败次数；空白日期表示无可用样本。", self.reload_calendar))
        calendar_bar.addStretch()
        layout.addWidget(QLabel("热力：无样本（灰）　0次（浅绿）　失败较少（浅红）→ 较多（深红）；颜色按当月最大失败数归一化"))
        self.calendar = QTableWidget(6, 7); self.calendar.setHorizontalHeaderLabels(["周一", "周二", "周三", "周四", "周五", "周六", "周日"])
        self.calendar.setItemDelegate(HeatmapDelegate(self.calendar))
        self.calendar.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.calendar.verticalHeader().hide(); self.calendar.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.calendar.setWordWrap(True); self.calendar.setTextElideMode(Qt.ElideNone)
        self.calendar.setMinimumHeight(370)
        self.calendar.setEditTriggers(QTableWidget.NoEditTriggers); self.calendar.setToolTip("红色深浅按当月每日失败数归一化，越深失败越多；浅绿0表示存在样本但无失败，灰色—表示没有统计样本；悬停查看具体数量。")
        layout.addWidget(self.calendar, 2)
        self.mode.currentIndexChanged.connect(self.update_mode); self.update_mode()
        self.trend_mode.currentIndexChanged.connect(self.render_trend)
        self.rank_mode.currentIndexChanged.connect(self.render_ranking)
        child_tooltips(self)

    @staticmethod
    def chart_view(tip):
        view = StatisticsChartView(); view.setRenderHint(QPainter.Antialiasing); view.setMinimumHeight(300)
        view.setAccessibleDescription(tip); return view

    @staticmethod
    def replace_chart(view, chart):
        chart.setFont(view.font()); chart.setTitleFont(view.font())
        for axis in chart.axes(): axis.setLabelsFont(view.font()); axis.setTitleFont(view.font())
        previous = view.chart(); view.setChart(chart)
        if previous: previous.deleteLater()

    def render_trend(self):
        buckets = self.visual_payload.get("trends", {}).get(self.trend_mode.currentData(), [])
        self.trend_chart.setMinimumWidth(max(400, len(buckets) * 62 + 140))
        chart = QChart(); chart.legend().hide(); chart.setTitle("成功率趋势（成功数 ÷ 成功与失败合计）")
        if not any(item["successRate"] is not None for item in buckets):
            chart.setTitle("成功率趋势 · 当前范围无可计算样本")
            self.replace_chart(self.trend_chart, chart); return
        # Separate line segments prevent connecting across periods with no denominator.
        points = QScatterSeries(); points.setMarkerSize(9); points.setColor(QColor("#2563eb")); segment = None
        points.setPointLabelsVisible(True); points.setPointLabelsFormat("@yPoint%")
        points.setPointLabelsColor(QColor("#1d4ed8")); points.setPointLabelsClipping(False)
        for index, item in enumerate(buckets):
            if item["successRate"] is None: segment = None; continue
            if segment is None:
                segment = QLineSeries(); segment.setColor(QColor("#2563eb")); chart.addSeries(segment)
            segment.append(index, item["successRate"]); points.append(index, item["successRate"])
        chart.addSeries(points)
        x_axis = QCategoryAxis(); x_axis.setStartValue(-1)
        x_axis.setLabelsPosition(QCategoryAxis.AxisLabelsPositionOnValue)
        indices = sorted({round(i * (len(buckets) - 1) / min(7, max(1, len(buckets) - 1))) for i in range(min(8, len(buckets)))})
        for index in indices: x_axis.append(buckets[index]["label"], index)
        x_axis.setRange(-0.3, max(0.7, len(buckets) - 0.7)); x_axis.setLabelsAngle(-25)
        x_axis.setTitleText("按所选区间统计；首尾周/月可能不完整，悬停查看实际日期")
        y_axis = QValueAxis(); y_axis.setRange(0, 110); y_axis.setLabelFormat("%.0f%%")
        y_axis.setTickType(QValueAxis.TicksDynamic); y_axis.setTickAnchor(0); y_axis.setTickInterval(25)
        chart.addAxis(x_axis, Qt.AlignBottom); chart.addAxis(y_axis, Qt.AlignLeft)
        for series in chart.series(): series.attachAxis(x_axis); series.attachAxis(y_axis)
        def hovered(point, active):
            if not active: QToolTip.hideText(); return
            item = buckets[round(point.x())]
            QToolTip.showText(QCursor.pos() + QPoint(20, 28), f'{item["label"]}（{item["start"]} 至 {item["end"]}）\n成功率 {item["successRate"]:.2f}%\n成功 {item["success"]} · 失败 {item["failure"]} · 分母 {item["denominator"]}\n曾失败执行 {item.get("historicalFailure", 0)} · 已恢复 {item.get("recovered", 0)}', self.trend_chart)
        points.hovered.connect(hovered)
        self.replace_chart(self.trend_chart, chart)

    def render_ranking(self):
        metric = self.rank_mode.currentData(); rows = self.visual_payload.get("rankings", {}).get(metric, [])
        details = self.visual_payload.get("failureDetails", {}).get(metric, rows)
        self.table.setRowCount(len(details))
        for row, item in enumerate(details):
            values = [item["name"], item["total"], item["success"], item["failure"], item["other"],
                      "—" if item["successRate"] is None else f'{item["successRate"]:.2f}%',
                      "—" if item["failureRate"] is None else f'{item["failureRate"]:.2f}%', item.get("historicalFailure", 0), item.get("recovered", 0)]
            for col, value in enumerate(values):
                cell = QTableWidgetItem(str(value))
                cell.setToolTip(str(value) if col else f'{value}\n分组依据：{"计划ID与应用" if item.get("identityBasis") == "schedule" else "名称与应用（缺少计划ID）"}\n曾用名：{"、".join(item.get("aliases", [item["name"]]))}')
                self.table.setItem(row, col, cell)
        chart = QChart(); chart.legend().hide(); chart.setTitle("失败率排行（%）" if metric == "rate" else "失败执行数排行")
        shown = list(reversed(rows[:20]))
        self.rank_chart.setMinimumHeight(max(300, len(shown) * 30 + 100))
        if shown:
            barset = QBarSet("失败率" if metric == "rate" else "失败次数"); barset.setColor(QColor("#ef4444"))
            barset.setLabelColor(QColor("#991b1b")); barset.setLabelFont(self.rank_chart.font())
            barset.append([item["failureRate"] if metric == "rate" else item["failure"] for item in shown])
            series = QHorizontalBarSeries(); series.append(barset); chart.addSeries(series)
            series.setLabelsVisible(True); series.setLabelsPosition(QHorizontalBarSeries.LabelsOutsideEnd)
            series.setLabelsFormat("@value%" if metric == "rate" else "@value")
            # Qt uses significant digits here, not decimal places. Preserve the
            # backend's two-decimal rates and the full integer execution count.
            series.setLabelsPrecision(15)
            axis = QBarCategoryAxis(); axis.append([f'{len(shown)-i}. {item["name"][:24]}{"…" if len(item["name"]) > 24 else ""}' for i, item in enumerate(shown)])
            chart.addAxis(axis, Qt.AlignLeft); series.attachAxis(axis)
            values = QValueAxis(); values.setRange(0, 115 if metric == "rate" else max(item["failure"] for item in shown) * 1.2)
            if metric == "rate":
                values.setTickType(QValueAxis.TicksDynamic); values.setTickAnchor(0); values.setTickInterval(25)
            values.setLabelFormat("%.0f%%" if metric == "rate" else "%.0f"); chart.addAxis(values, Qt.AlignBottom); series.attachAxis(values)
            def hovered(active, index):
                if not active: QToolTip.hideText(); return
                item = shown[index]
                QToolTip.showText(QCursor.pos() + QPoint(20, 28), f'{item["name"]}\n失败样本 {item["failure"]} · 失败率 {item["failureRate"]:.2f}%\n分母 {item["denominator"]}\n曾失败执行 {item.get("historicalFailure", 0)} · 已恢复 {item.get("recovered", 0)}', self.rank_chart)
            barset.hovered.connect(hovered)
        else: chart.setTitle("失败RPA排行 · 当前范围无失败样本")
        self.replace_chart(self.rank_chart, chart)

    def update_mode(self):
        custom = self.mode.currentIndex() == 2
        self.periods.setCurrentIndex(self.mode.currentIndex())
        self.end.setEnabled(custom)

    def bounds(self):
        day = self.start.date().toPython()
        if self.mode.currentIndex() == 0:
            day = self.month_picker.date().toPython()
            return day.replace(day=1), day.replace(day=calendar.monthrange(day.year, day.month)[1])
        if self.mode.currentIndex() == 1:
            return self.week_picker.bounds()
        return day, self.end.date().toPython()

    def reload(self):
        if self.loading: return
        start, end = self.bounds()
        if start > end: QMessageBox.warning(self, "日期错误", "开始日期不能晚于结束日期"); return
        rpa = self.selected_rpa()
        if rpa is None: return
        if self.mode.currentIndex() == 0: self.calendar_month.setDate(QDate(start.year, start.month, 1))
        self.loading = True; self.refresh.setEnabled(False)
        self.host.run_cli(self.query_arguments(start, end, rpa), self.loaded, "运行统计", self.failed)

    def selected_rpa(self):
        return self.rpa.values()

    @staticmethod
    def query_arguments(start, end, rpas):
        args = ["statistics", "--start", start.isoformat(), "--end", end.isoformat()]
        for name in rpas: args.extend(["--rpa", name])
        return args

    def failed(self, message):
        self.loading = False; self.refresh.setEnabled(True); QMessageBox.warning(self, "统计失败", message)

    def loaded(self, payload):
        self.loading = False; self.refresh.setEnabled(True)
        self.rpa.set_names(payload["availableRpas"])
        self.visual_payload = payload; self.render_trend(); self.render_ranking()
        today = payload.get("today", {})
        self.today_rate.setText("—" if today.get("successRate") is None else f'{today["successRate"]:.2f}%')
        self.today_total.setText(str(today.get("total", "—")))
        self.today_hint.setText(f'北京时间 {today.get("date", "当天")} · 沿用本次RPA选择和统计口径 · 运行数含未计入成功率分母的样本；重试合并按根执行日期归属')
        stats = payload["summary"]; rate = "—" if stats["successRate"] is None else f'{stats["successRate"]:.2f}%'
        scope = f'所选 {len(payload.get("selectedRpas", []))} 个RPA' if payload.get("selectedRpas") else "全部RPA"
        self.summary.setText(f'{payload["start"]} 至 {payload["end"]} · {scope}   成功率 {rate}   成功 {stats["success"]} / 分母 {stats["denominator"]}   失败 {stats["failure"]}   其他 {stats["other"]}\n曾失败执行 {stats.get("historicalFailure", 0)} · 其中已恢复 {stats.get("recovered", 0)}（另列，不重复计入分母）')
        rules = payload["rules"]
        mode = "原始执行口径：同一执行ID曾失败即保留失败，成功恢复另列；不是尝试次数" if rules["retry_mode"] == "attempts" else "最终结果口径：同ID当前状态或明确重试链最新状态，历史失败另列，归属原执行日期"
        self.info.setText(f'当前口径：{mode}；循环任务{"剔除" if rules["exclude_loops"] else "保留"}；高级任务{"剔除" if rules.get("exclude_advanced", False) else "保留"}（已剔除 {payload.get("excludedAdvanced", 0)} 个样本）。\n本地记录覆盖：{payload["coverageStart"] or "无"} 至 {payload["coverageEnd"] or "无"}。覆盖范围不代表每天完整；无数据不等于零失败。无日期记录 {payload["invalidDates"]}，缺少链根记录 {payload["incompleteChainRecords"]}。')
        self.info.setText(self.info.text() + '\n' + payload.get("historyNote", "") + '\n' + payload.get("groupingNote", ""))
        verification = payload.get("statusSync", {})
        if verification:
            self.info.setText(self.info.text() + f'\n当前状态最近复核批次：{verification.get("updatedAt", "未知")}，范围 {verification.get("start", "")} 至 {verification.get("end", "")}；查询 {verification.get("queried", 0)}，状态变更 {verification.get("changed", 0)}，失败 {verification.get("queryFailed", 0)}，本批尚待复核 {verification.get("deferred", 0)}。统计仍为本地快照。')
        self.query_calendar(payload.get("selectedRpas", []))

    def reload_calendar(self):
        self.query_calendar(self.selected_rpa())

    def query_calendar(self, rpa):
        self.calendar_revision += 1; revision = self.calendar_revision
        day = self.calendar_month.date().toPython().replace(day=1)
        end = day.replace(day=calendar.monthrange(day.year, day.month)[1])
        self.host.run_cli(self.query_arguments(day, end, rpa), lambda payload: self.calendar_loaded(payload) if revision == self.calendar_revision else None, "月历统计")

    def calendar_loaded(self, payload):
        start = date.fromisoformat(payload["start"]); self.calendar.clearContents()
        rows = (start.weekday() + calendar.monthrange(start.year, start.month)[1] + 6) // 7
        self.calendar.setRowCount(rows)
        row_height = max(58, self.calendar.fontMetrics().lineSpacing() * 2 + 18)
        for row in range(rows): self.calendar.setRowHeight(row, row_height)
        self.calendar.setMinimumHeight(rows * row_height + self.calendar.horizontalHeader().height() + 6)
        maximum = max((value["failure"] for value in payload["daily"].values()), default=0)
        for day in range(1, calendar.monthrange(start.year, start.month)[1] + 1):
            key = start.replace(day=day).isoformat(); stats = payload["daily"].get(key)
            cell = QTableWidgetItem(f'{day}\n失败 {stats["failure"] if stats else "—"}')
            cell.setTextAlignment(Qt.AlignCenter)
            cell.setToolTip(f'{key}：成功 {stats["success"]}，失败 {stats["failure"]}，其他 {stats["other"]}；曾失败执行 {stats.get("historicalFailure", 0)}，已恢复 {stats.get("recovered", 0)}' if stats else f'{key}：无统计样本')
            if not stats: cell.setBackground(QColor("#f1f5f9")); cell.setForeground(QColor("#64748b"))
            elif not stats["failure"]: cell.setBackground(QColor("#ecfdf5")); cell.setForeground(QColor("#166534"))
            else:
                strength = stats["failure"] / maximum
                cell.setBackground(QColor.fromRgb(int(254 - 69 * strength), int(226 - 198 * strength), int(226 - 198 * strength)))
                cell.setForeground(QColor("#ffffff" if strength >= 0.55 else "#7f1d1d"))
            offset = start.weekday() + day - 1; self.calendar.setItem(offset // 7, offset % 7, cell)


class StatisticsRulesPage(QWidget):
    def __init__(self, host):
        super().__init__(); self.host = host
        layout = QVBoxLayout(self); layout.setContentsMargins(28, 24, 28, 24)
        title = QLabel("统计口径"); title.setStyleSheet("font-size:24px;font-weight:700"); layout.addWidget(title)
        self.loops = QCheckBox("剔除循环任务"); self.loops.setToolTip("统计时剔除以 10min_、20min_ 开头及巡检设置中循环任务名单内的任务。")
        self.advanced = QCheckBox("剔除高级任务")
        self.advanced.setToolTip("按现行高级任务识别规则剔除：原始taskName为空且robotName有值。统一影响成功率、RPA明细和失败月历；不删除记录，不影响巡检。")
        self.stopped = QCheckBox("将已停止 / 已取消计为失败"); self.stopped.setToolTip("勾选后停止状态计入失败和成功率分母；默认不计入。")
        self.retry = QComboBox(); self.retry.addItem("原始执行：同ID曾失败保留，恢复另列", "attempts"); self.retry.addItem("最终结果：同ID恢复 / 明确重试链合并", "final")
        self.retry.setToolTip("默认按执行ID去重，已证实失败不会因同ID后续成功消失；无法还原每次尝试次数。最终模式按当前状态或明确重试链判定，历史失败与恢复另列。无关联的同名成功不会替代原异常。")
        for widget in (self.loops, self.advanced, self.stopped, self.retry): layout.addWidget(widget)
        layout.addWidget(button("保存统计口径", "只保存统计设置；下一次计算使用新口径，不修改巡检设置或真实记录。", self.save))
        note = QLabel("成功率 = 成功数 ÷（成功数 + 失败数）。默认原始执行口径中，曾失败执行即使已恢复仍计失败，恢复单列。\n最终结果口径中，运行中、等待、未知和重试链最新状态未确认不进入分母；历史曾失败事实仍保留。\n失败证据按执行ID去重，多次巡检不增加次数，不推算未保存的尝试。以北京时间的原始触发日归属统计。人工已解决不等于成功证据。")
        note.setWordWrap(True); layout.addWidget(note)
        layout.addSpacing(30); layout.addWidget(QLabel("历史统计缓存"))
        self.cache_hint = QLabel("新版缓存最多100份，旧版快照保留供对账；每次重算本地执行及历史失败证据。清理派生缓存不会删除 execution_history.json。")
        self.cache_hint.setWordWrap(True); layout.addWidget(self.cache_hint)
        layout.addWidget(button("预览并清理统计缓存", "先预览缓存份数，确认后清理历史计算结果；不删除运行记录、异常证据、截图或巡检进度。", self.preview_cleanup))
        layout.addStretch()
        child_tooltips(self)

    def reload(self): self.host.run_cli(["statistics-rules"], self.loaded, "读取统计口径")

    def loaded(self, value):
        self.loops.setChecked(value["exclude_loops"]); self.stopped.setChecked(value["stopped_as_failure"])
        self.advanced.setChecked(value.get("exclude_advanced", False))
        self.retry.setCurrentIndex(max(0, self.retry.findData(value["retry_mode"])))

    def save(self):
        value = {"exclude_loops": self.loops.isChecked(), "exclude_advanced": self.advanced.isChecked(), "stopped_as_failure": self.stopped.isChecked(), "retry_mode": self.retry.currentData()}
        self.host.run_cli(["statistics-rules-save", json.dumps(value)], lambda result: QMessageBox.information(self, "已保存", "统计口径已保存，下次计算生效。"), "保存统计口径")

    def preview_cleanup(self): self.host.run_cli(["statistics-cache-clear"], self.confirm_cleanup, "预览统计缓存")

    def confirm_cleanup(self, result):
        if QMessageBox.question(self, "清理统计缓存", f'将清理 {result["count"]} 份历史统计结果。运行记录、异常证据、截图和巡检进度不受影响。是否继续？') != QMessageBox.Yes: return
        self.host.run_cli(["statistics-cache-clear", "--expected", result["version"]], lambda value: self.cache_hint.setText(f'已清理 {value["cleared"]} 份统计缓存。后续计算将重新生成。'), "清理统计缓存")
