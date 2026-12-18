"""排期重试预留框架。

后续实现边界：
1. GanttSource 从 PyTaskGantt 后端 API 或 PostgreSQL JSON 读取计划。
2. 按 robotClientName 匹配机器，解析任务开始/结束时间。
3. 结合预计运行时长和缓冲时间寻找空闲窗口。
4. 到点前再查询影刀实际运行状态；冲突时顺延。
5. 数据库连接只来自项目 .env。

上述基于甘特图的预测仍未启用。直接定时与空闲重试见 web_actions。
这里维护桌面工具与 Web 宿主共用的巡检时间计算。
"""
from __future__ import annotations

from datetime import datetime, timedelta


def calculate_next_due(now: datetime, settings: dict) -> datetime | None:
    if settings.get("paused"):
        return None
    try:
        start_h, start_m = map(int, settings.get("start_time", "08:00").split(":"))
        end_h, end_m = map(int, settings.get("end_time", "17:30").split(":"))
        start = now.replace(hour=start_h, minute=start_m, second=0, microsecond=0)
        end = now.replace(hour=end_h, minute=end_m, second=0, microsecond=0)
        frequency = max(1, int(settings.get("frequency_minutes", 10)))
        if now < start:
            return start
        if now > end:
            return start + timedelta(days=1)
        steps = int((now - start).total_seconds() // (frequency * 60)) + 1
        due = start + timedelta(minutes=steps * frequency)
        return due if due <= end else start + timedelta(days=1)
    except (AttributeError, TypeError, ValueError):
        return None


def should_start_scheduled_scan(now: datetime, settings: dict, next_due: datetime | None, scan_in_progress: bool) -> bool:
    return bool(
        not scan_in_progress
        and not settings.get("paused")
        and next_due
        and now >= next_due
    )
