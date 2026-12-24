"""Alert and schedule regression cases retained from the original desktop host."""
from datetime import datetime
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.web_console import parse_local_time
from rpa_monitor.scheduling import calculate_next_due, should_start_scheduled_scan


class AlertAndScheduleTests(unittest.TestCase):
    def test_tray_worker_projects_latest_pending_snapshot_and_hides_secrets(self):
        from app.web_console import _scan_tray_rows

        notices = [{"type": "new_error", "jobUuid": str(i)} for i in range(9)]
        records = [
            {"job": {"jobUuid": str(i), "robotName": "库存核对", "robotClientName": "bot1",
                     "triggerTime": "2026-09-20 08:17:00", "remark": '按钮超时\n{"token":"sensitive"}'},
             "needsAttention": True} for i in range(8)
        ]
        records[1]["resolved"] = True
        records[2]["handlingStatus"] = "ignored"
        records[3]["needsAttention"] = False
        records[4]["autoRetry"] = {"accepted": True}
        records[5]["latestExecution"] = {"status": "running"}
        records[6]["latestExecution"] = {"status": "created"}
        records[7]["job"]["issueSummary"] = "子任务未执行（已取消）"
        with tempfile.TemporaryDirectory() as folder, patch("app.web_console.DATA_DIR", Path(folder)):
            self.assertIsNone(_scan_tray_rows(notices))
            (Path(folder) / "anomalies.ndjson").write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in records), encoding="utf-8-sig")
            rows = _scan_tray_rows(notices)
        self.assertEqual(set(rows), {"0", "4", "7"})  # ID 8 absent from the ledger, e.g. recycled
        self.assertNotIn("sensitive", str(rows))
        self.assertIn("按钮超时", rows["0"]["summary"])
        self.assertEqual(rows["0"]["task"], "库存核对")
        self.assertEqual(rows["4"]["retryState"], "accepted")
        self.assertEqual(rows["7"]["summary"], "子任务未执行（已取消）")

    def test_tray_shortens_actual_ledger_pattern_and_never_repeats_task_or_ai(self):
        from app.web_console import _scan_tray_rows, _tray_batch, _tray_message
        task = "测试_示例店铺_预约任务03"
        raw = ("【[已遮盖]】任务失败，在【飞书台账】中第256行：出错："
               "已提交 0 单 | 已提交跳过14单 | 待处理或异常 3 单 | 令牌：private")
        record = {"needsAttention": True, "job": {"jobUuid": "id", "taskName": task, "remark": raw},
                  "analysis": {"summary": f"任务「{task}」已经重试成功", "allow_retry": True},
                  "autoRetry": {"accepted": True, "response": {"token": "private"}}}
        notices = [{"type": "new_error", "jobUuid": "id"},
                   {"type": "analysis", "jobUuid": "id", "message": record["analysis"]["summary"]}]
        with tempfile.TemporaryDirectory() as folder, patch("app.web_console.DATA_DIR", Path(folder)):
            (Path(folder) / "anomalies.ndjson").write_text(json.dumps(record), encoding="utf-8")
            rows = _scan_tray_rows(notices)
        entries = _tray_batch({"trayRows": rows, "notifications": notices}, set())
        self.assertEqual(len(entries), 1)
        self.assertEqual(_tray_message(entries[0]), (task, "飞书台账第256行，待处理或异常 3 单\nAI 自动重试已受理，结果待确认"))
        self.assertNotIn("private", str(rows))

    def test_tray_retry_uses_structured_state_only(self):
        from app.web_console import _tray_retry_state, _tray_summary
        for item, expected in [
            ({"analysis": {"allow_retry": True}}, "suggested"),
            ({"analysis": {"allow_retry": False}}, "not_recommended"),
            ({"autoRetry": {"accepted": False, "blocked_reasons": ["guard"]}}, "blocked"),
            ({"aiState": "failed_waiting"}, "ai_failed"),
            ({"aiState": "failed_waiting", "analysis": {"allow_retry": True}}, "unknown"),
            ({"aiState": "skipped_loop"}, "not_retried"),
            ({"autoRetry": {"accepted": "true"}}, "unknown"),
            ({"analysis": {"summary": "已重试成功"}}, "unknown"),
        ]:
            self.assertEqual(_tray_retry_state(item), expected)
        self.assertEqual(_tray_summary("读取超时 30 秒。请检查网络", "导出"), "读取超时 30 秒")
        self.assertEqual(_tray_summary("任务失败，出错：按钮定位超时 https://example.invalid/a", "导出"), "按钮定位超时")
        self.assertEqual(_tray_summary("【[已遮盖]】", "导出"), "")
        self.assertEqual(_tray_summary("读取失败 3 单", "3"), "读取失败 3 单")
        self.assertEqual(_tray_summary("3 单尚未处理", "3"), "3 单尚未处理")
        self.assertEqual(_tray_summary("导出失败", "导出"), "导出失败")
        self.assertEqual(_tray_summary("任务「日报」执行失败，读取超时", "日报"), "读取超时")

    def test_tray_differentiates_retry_refusal_from_unknown_submission(self):
        from app.web_console import _tray_retry_state
        from rpa_monitor import monitor
        from rpa_monitor.yingdao import OpenAPIError
        for error, expected in ((OpenAPIError(403), "failed"), (OpenAPIError(503, transient=True), "unknown"),
                                (TimeoutError(), "unknown"), (OSError("local save failed"), "unknown")):
            record = {"job": {"jobUuid": "id", "taskName": "报表导出"}, "needsAttention": True}
            persisted = dict(record)
            with patch.object(monitor, "analyze", return_value={"allow_retry": True}), \
                    patch.object(monitor, "read_ndjson", side_effect=lambda name: [persisted] if name == "anomalies.ndjson" else []), \
                    patch.object(monitor, "automatic_retry", side_effect=error):
                _, notices = monitor._analyze_pending([record], [], {"ai_auto_retry": True})
                self.assertEqual(record["aiState"], "done")
                self.assertEqual(record["nextAiAttempt"], "")
                self.assertEqual(_tray_retry_state(record), expected)
                _, repeated = monitor._analyze_pending([record], [], {"ai_auto_retry": True})
                self.assertEqual(repeated, [])
                monitor.automatic_retry.assert_called_once()
            self.assertEqual(notices[0]["retryState"], expected)
            self.assertNotIn("分析失败", notices[0]["message"])

    def test_handled_while_analyzing_never_retries(self):
        from rpa_monitor import monitor
        for action in ("resolved", "ignored", "recycled", "missing"):
            record = {"job": {"jobUuid": "example", "taskName": "报表导出"}, "needsAttention": True}
            saved = {"anomalies.ndjson": [dict(record)], "recycle_bin.ndjson": []}

            def analyze(*args):
                if action == "recycled":
                    saved["recycle_bin.ndjson"] = [record]
                elif action == "missing":
                    saved["anomalies.ndjson"] = []
                else:
                    saved["anomalies.ndjson"][0]["handlingStatus"] = action
                return {"allow_retry": True}

            with (patch.object(monitor, "analyze", side_effect=analyze),
                  patch.object(monitor, "read_ndjson", side_effect=saved.__getitem__),
                  patch("rpa_monitor.web_actions.reserved_for_manual", return_value=False),
                  patch.object(monitor, "automatic_retry") as retry):
                monitor._analyze_pending([record], [], {"ai_auto_retry": True})
                self.assertEqual(record["aiState"], "done")
                retry.assert_not_called()

    def test_next_due_advances_to_next_frequency_slot(self):
        settings = {"start_time": "08:00", "end_time": "17:30", "frequency_minutes": 10}
        self.assertEqual(
            calculate_next_due(datetime(2026, 9, 20, 14, 40, 1), settings),
            datetime(2026, 9, 20, 14, 50),
        )

    def test_next_due_rolls_to_tomorrow_after_window(self):
        settings = {"start_time": "08:00", "end_time": "17:30", "frequency_minutes": 10}
        self.assertEqual(
            calculate_next_due(datetime(2026, 9, 20, 17, 31), settings),
            datetime(2026, 9, 21, 8, 0),
        )

    def test_due_scan_is_blocked_only_by_another_scan(self):
        settings = {"paused": False}
        due = datetime(2026, 9, 20, 14, 40)
        now = datetime(2026, 9, 20, 14, 40, 1)
        self.assertTrue(should_start_scheduled_scan(now, settings, due, False))
        self.assertFalse(should_start_scheduled_scan(now, settings, due, True))

    def test_paused_or_future_scan_does_not_start(self):
        due = datetime(2026, 9, 20, 14, 50)
        now = datetime(2026, 9, 20, 14, 40)
        self.assertFalse(should_start_scheduled_scan(now, {"paused": False}, due, False))
        self.assertFalse(should_start_scheduled_scan(now, {"paused": True}, now, False))

    def test_last_scan_timestamp_is_converted_to_local_naive_time(self):
        parsed = parse_local_time("2026-09-20T14:40:14+08:00")
        self.assertIsNotNone(parsed)
        self.assertIsNone(parsed.tzinfo)
