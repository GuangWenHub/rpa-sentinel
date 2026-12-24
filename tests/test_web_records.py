import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from rpa_monitor import storage, web_records
from rpa_monitor.web_records import WebRecords, find_current, row_revision


class WebRecordsTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for guard in (patch.object(storage, "DATA_DIR", self.root), patch.object(storage, "ensure_layout")):
            guard.start()
            self.addCleanup(guard.stop)
        self.api = WebRecords()
        self.day = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)

    def sample(self, uid="example", state="error", minutes=50, **extra):
        return {"jobUuid": uid, "taskName": "每日报表", "robotName": "报表应用", "robotClientName": "bot1",
                "triggerTime": self.day.isoformat(), "startTime": (self.day + timedelta(minutes=10)).isoformat(),
                "endTime": (self.day + timedelta(minutes=minutes)).isoformat(), "status": state, **extra}

    def put(self, runs, issues=(), recycled=()):
        for name, rows in (("anomalies.ndjson", issues), ("recycle_bin.ndjson", recycled)):
            (self.root / name).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                                          encoding="utf-8-sig")
        (self.root / "run_records.json").write_text(json.dumps(runs, ensure_ascii=False, indent=2),
                                                    encoding="utf-8-sig")

    def records(self, view="attention", **kwargs):
        return self.api.handle("records", {"view": view, **kwargs})

    def test_overview_and_historical_slot_keep_first_failure_after_same_id_success(self):
        job = self.sample(remark='导出超时，token=hidden')
        issue = {"job": job, "needsAttention": True, "resolved": True,
                 "analysis": {"summary": "任务超时 https://example.invalid/secret", "source": "private",
                              "likely_causes": ["下载慢"], "suggestions": ["延长等待", "密钥：private"]}}
        self.put([self.sample(state="finish", minutes=120)], [issue])
        rows = self.api.handle("overview", {})["rows"]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["state"], rows[0]["currentState"], rows[0]["mark"]),
                         ("异常", "完成", "已解决"))
        self.assertTrue(rows[0]["recovered"])
        self.assertEqual(rows[0]["failureTime"], int((self.day + timedelta(minutes=50)).timestamp()) * 1000)
        self.assertIn("延长等待", rows[0]["ai"])
        self.assertIn("下载慢", rows[0]["ai"])
        for sensitive in ("hidden", "secret", "private", "token="):
            self.assertNotIn(sensitive, str(rows))
        self.assertEqual(self.records("runs")["rows"][0]["state"], "完成")
        self.assertEqual(self.records("runs", date=self.day.date().isoformat(), slot=1)["total"], 1)
        self.assertEqual(self.records("runs", date=self.day.date().isoformat(), slot=0)["total"], 0)
        self.assertEqual(self.records()["rows"][0]["duration"], 40 * 60)
        self.assertEqual(self.records()["rows"][0]["robot"], "bot1")

    def test_loop_advanced_attention_and_pagination(self):
        first = self.sample("a", taskName="", robotName="高级应用")
        second = self.sample("b", taskName="10min_巡检", consecutiveErrorCount=2, robotClientName="admin")
        self.put([first, second], [{"job": first, "needsAttention": True}, {"job": second}])
        self.assertEqual(self.records()["total"], 1)
        self.assertEqual(self.records("errors", advanced=True)["rows"][0]["name"], "高级应用")
        self.assertEqual(self.records("errors", excludeLoop=True)["total"], 1)
        self.assertEqual(self.records("errors", excludeLoop=True, excludeAdvanced=True)["total"], 0)
        self.assertEqual(self.records("errors", q="AdMiN")["rows"][0]["streak"], 2)
        self.assertEqual(self.records("runs", robot="bot1", id="b")["total"], 0)
        self.assertEqual(self.records("runs", limit=1, offset=1)["rows"][0]["id"], "b")
        self.assertTrue(self.records("runs", limit=1)["hasMore"])
        self.assertEqual(self.records("runs", q="% OR 1=1")["total"], 0)
        self.assertEqual(self.records("runs")["robots"], ["admin", "bot1"])
        storage.write_json("settings.json", {"loop_task_names": ["高级应用"]})
        self.assertEqual(self.records("runs", excludeLoop=True)["total"], 0)

    def test_verified_failure_summary_is_display_only(self):
        uid = "00000000-0000-0000-0000-000000000001"
        job = self.sample(uid, robotClientUuid="test-client", robotUuid="test-app")
        job["failureEvents"] = [{"start": int(datetime.fromisoformat(job["startTime"]).timestamp()*1000),
                                 "end": int(datetime.fromisoformat(job["endTime"]).timestamp()*1000)}]
        self.put([job], [{"job": job, "needsAttention": True}])
        original = {p: p.read_bytes() for p in self.root.iterdir()}
        detail = {**job, "remark": " ", "jobRemark": "【" + uid + "】报表日期异常 token=unsafe",
                  "screenshotUrl": "https://example.invalid/unsafe"}
        before = self.records()["rows"][0]
        for change in ({"jobUuid": "different"}, {"startTime": ""}, {"status": "finish"},
                       {"endTime": job["startTime"]}, {"robotClientUuid": "different"},
                       {"robotUuid": "different"}, {"jobRemark": "【" + uid[:-1] + "2】错配"}):
            with self.assertRaises(ValueError):
                web_records.cache_failure_detail(uid, {**detail, **change})
        self.assertTrue(web_records.cache_failure_detail(uid, detail))
        self.assertFalse(web_records.cache_failure_detail(uid, detail))
        self.api = WebRecords()
        for view in ("attention", "runs"):
            item = self.records(view, q="报表日期异常")["rows"][0]
            self.assertEqual(item["summary"], "报表日期异常 …")
            self.assertEqual(item["mark"], before["mark"])
            self.assertEqual(item["revision"], before["revision"])
        for p, value in original.items():
            self.assertEqual(p.read_bytes(), value)
        self.put([self.sample(uid, minutes=65)], [{"job": job, "needsAttention": True}])
        self.assertEqual(self.records()["rows"][0]["summary"], "")

    def test_reject_conflicting_snapshot_or_recycled_run(self):
        job = self.sample(robotClientUuid="test-client")
        issue = {"job": {**job, "robotClientUuid": "other"}, "needsAttention": True}
        detail = {**job, "remark": "报表日期异常"}
        self.put([job], [issue])
        with self.assertRaises(ValueError):
            web_records.cache_failure_detail("example", detail)
        self.put([job], recycled=[{"job": job}])
        with self.assertRaises(ValueError):
            web_records.cache_failure_detail("example", detail)

    def test_existing_failure_summary_is_not_replaced(self):
        job = self.sample(remark="已有错误")
        self.put([job], [{"job": job, "needsAttention": True}])
        with self.assertRaises(ValueError):
            web_records.cache_failure_detail("example", self.sample(remark="不同错误"))
        self.assertEqual(self.records()["rows"][0]["summary"], "已有错误")

    def test_mark_restore_and_stale_write_protection(self):
        job = self.sample()
        self.put([job], [{"job": job, "needsAttention": True}])
        first = self.records()["rows"][0]
        self.assertEqual(row_revision(*find_current(first["id"])), first["revision"])
        def change(row, label):
            return self.api.handle("mark", {"id": row["id"], "revision": row["revision"], "mark": label})
        with patch.object(web_records, "iter_executions", side_effect=AssertionError("cache miss")):
            self.assertEqual(self.records("runs")["total"], 1)
            storage.write_json("settings.json", {"paused": True})
            self.assertEqual(self.records("runs")["total"], 1)
        result = change(first, "已解决")
        self.assertEqual(self.records()["rows"][0]["mark"], "已解决")
        self.assertFalse(self.records()["rows"][0]["recovered"])
        with self.assertRaises(ValueError):
            change(first, "无需处理")
        result = change(result, "回收站")
        self.assertEqual(self.records()["total"], 0)
        self.assertEqual(self.records("recycle")["rows"][0]["revision"], result["revision"])
        with self.assertRaises(ValueError):
            find_current(first["id"])
        result = change(result, "恢复")
        self.assertEqual(result["mark"], "已解决")
        self.assertEqual(change(result, "待处理")["mark"], "待处理")
        self.assertEqual(self.records("recycle")["total"], 0)
        self.assertEqual(self.records()["rows"][0]["mark"], "待处理")
        self.assertEqual(self.records("runs")["rows"][0]["state"], "异常")

    def test_concurrent_mark_has_one_winner(self):
        self.put([], [{"job": self.sample(), "needsAttention": True}])
        row = self.records()["rows"][0]
        def submit(label):
            try:
                return self.api.handle("mark", {"id": row["id"], "revision": row["revision"], "mark": label})["ok"]
            except ValueError:
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(submit, ["已解决", "无需处理"])), 1)

    def test_recycle_compensates_partial_write(self):
        self.put([], [{"job": self.sample(), "needsAttention": True}])
        row = self.records()["rows"][0]
        write = storage.write_ndjson
        def fail(source, rows):
            if source == "anomalies.ndjson":
                raise PermissionError("private")
            return write(source, rows)
        with patch.object(storage, "write_ndjson", side_effect=fail), self.assertRaises(ValueError):
            self.api.handle("mark", {"id": row["id"], "revision": row["revision"], "mark": "回收站"})
        self.assertEqual(self.records()["total"], 1)
        self.assertEqual(self.records("recycle")["total"], 0)

    def test_screenshot_validates_owner_type_size_and_membership(self):
        location = self.root / "screenshots"
        location.mkdir()
        image = location / "example.png"
        raw = b"\x89PNG\r\n\x1a\nabc"
        image.write_bytes(raw)
        def point(path):
            self.put([], [{"job": self.sample(screenshotPath=str(path)), "needsAttention": True}])
        def read():
            return self.api.handle("screenshot", {"id": "example"})["image"]
        point(image)
        self.assertEqual(read(), "data:image/png;base64," + base64.b64encode(raw).decode())
        self.assertTrue(self.records()["rows"][0]["hasScreenshot"])
        self.assertNotIn(str(self.root), str(self.records()))
        with patch.object(web_records, "_MAX_IMAGE", 2), self.assertRaises(ValueError):
            read()
        image.write_bytes(b"<svg/>")
        with self.assertRaises(ValueError):
            read()
        for path in (location / "other.png", self.root / "example.png"):
            path.write_bytes(raw)
            point(path)
            with self.assertRaises(ValueError):
                read()
        self.put([], [], [{"job": self.sample(screenshotPath=str(image))}])
        with self.assertRaises(ValueError):
            read()

    def test_retry_state_requires_a_live_observation(self):
        today = datetime.now().date().isoformat()
        job = self.sample(triggerTime=today, endTime=today)
        self.put([job], [{"job": job, "needsAttention": True,
                          "analysis": {"allow_retry": True}, "autoRetry": {"accepted": True}}])
        self.assertEqual(self.api.handle("overview", {})["retries"], [])
        self.put([job], [{"job": job, "needsAttention": True, "latestExecution": {"status": "created"}}])
        self.assertEqual(self.api.handle("overview", {})["retries"][0]["retryState"], "等待调度")
        self.assertEqual(self.records(mark="重试中")["total"], 1)

    def test_large_rows_and_broken_input_do_not_fall_back_to_stale_index(self):
        self.put([self.sample("first", remark="x" * 90000), self.sample("second", state="finish")])
        self.assertEqual(self.records("runs")["total"], 2)
        target = self.root / "run_records.json"
        target.write_text('[{"jobUuid":"first"},', encoding="utf-8")
        with self.assertRaises(ValueError):
            self.records("runs")
        self.put([self.sample("third")])
        self.assertEqual(self.records("runs")["rows"][0]["id"], "third")

    def test_reject_invalid_filters_and_unknown_actions(self):
        self.put([])
        for bad in ({"limit": 0}, {"offset": -1}, {"slot": 40}, {"date": "abc"}, {"excludeLoop": "yes"},
                    {"date": self.day.date().isoformat(), "slot": 48}, {"view": "raw"}, {"id": ["a"]}):
            with self.assertRaises(ValueError):
                self.api.handle("records", {"view": "runs", **bad})
        with self.assertRaises(ValueError):
            self.api.handle("run_command", {})
