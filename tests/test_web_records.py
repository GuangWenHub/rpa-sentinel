import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from rpa_monitor import storage, web_records, monitor, terminal_sync, execution_history, recovery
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

    def test_cached_evidence_survives_same_id_retry_without_spreading(self):
        first = self.sample()
        self.put([first], [{"job": first, "needsAttention": True}])
        self.assertTrue(web_records.cache_failure_detail("example", self.sample(remark="日期校验异常")))
        result = self.api.handle("timeline", {"id": "example"})
        self.assertEqual([e.get("summary") for e in result["events"]], ["日期校验异常"])
        later = monitor._merge([first], [self.sample(minutes=65)])[0]
        self.put([later], [{"job": first, "needsAttention": True}])
        events = self.api.handle("timeline", {"id": "example"})["events"]
        self.assertEqual([e.get("summary") for e in events], ["日期校验异常", None])
        self.assertEqual(self.records()["rows"][0]["failureCount"], 2)
        self.assertEqual(self.records()["rows"][0]["summary"], "")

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

    def test_batch_selected_only_single_write_and_round_trip(self):
        jobs = [self.sample(str(i)) for i in range(3)]
        self.put(jobs, [{"job": j, "needsAttention": True} for j in jobs])
        rows = self.records()["rows"]
        chosen = [rows[2], rows[0]]
        def commit(items, mark):
            return self.api.handle("batch-mark", {"items": items, "mark": mark, "confirmed": True})["items"]
        with patch.object(storage, "write_ndjson", wraps=storage.write_ndjson) as save:
            result = commit(chosen, "无需处理")
            self.assertEqual(save.call_count, 1)
        self.assertEqual([x["id"] for x in result], ["2", "0"])
        self.assertEqual([x["mark"] for x in self.records()["rows"]], ["无需处理", "待处理", "无需处理"])
        moved = commit(result, "回收站")
        self.assertEqual(self.records()["total"], 1)
        self.assertEqual(self.records("recycle")["total"], 2)
        restored = commit(moved, "恢复")
        self.assertEqual([r["mark"] for r in restored], ["无需处理"] * 2)
        self.assertEqual(len(commit(restored, "待处理")), 2)
        self.assertEqual(self.records(mark="待处理")["total"], 3)

    def test_batch_invalid_duplicate_or_stale_never_partially_marks(self):
        jobs = [self.sample(str(i)) for i in range(2)]
        self.put(jobs, [{"job": j, "needsAttention": True} for j in jobs])
        a, b = self.records()["rows"]
        with patch.object(storage, "write_ndjson") as save:
            for values, confirmed in (([a], False), ([], True), ([a, a], True), ([a, {}], True),
                                      ([a, {**b, "revision": "stale"}], True), ([a] * 51, True)):
                with self.assertRaises(ValueError):
                    self.api.handle("batch-mark", {"items": values, "mark": "已解决", "confirmed": confirmed})
            save.assert_not_called()
        self.assertEqual(self.records(mark="待处理")["total"], 2)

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

    def test_moved_images_are_local_for_web_and_patrol_without_editing_ledgers(self):
        from rpa_monitor.screenshots import stored_reference
        folder = self.root / "screenshots"
        folder.mkdir()
        current = folder / "example.png"
        raw = b"\x89PNG\r\n\x1a\nlocal"
        current.write_bytes(raw)
        portable = stored_reference(str(current), "example")
        self.assertEqual(portable, "data/screenshots/example.png")
        previous = self.root / "archive" / portable
        previous.parent.mkdir(parents=True)
        previous.write_bytes(raw + b"DO NOT READ")
        for ref in (str(previous), r"D:\old\data\screenshots\example.png", portable):
            job = self.sample(screenshotPath=ref, remark="timeout")
            row = {"job": job, "needsAttention": True}
            self.put([job], [row])
            source = self.root / "anomalies.ndjson"
            before = source.read_bytes()
            self.assertTrue(self.records()["rows"][0]["hasScreenshot"])
            image = self.api.handle("screenshot", {"id": "example"})["image"]
            self.assertEqual(base64.b64decode(image.split(",")[1]), raw)
            with patch.object(monitor, "analyze", return_value={}) as analyze:
                monitor._analyze_pending([row], [job], {"ai_auto_retry": False})
                analyze.assert_called_once_with(job, str(current))
            self.assertEqual(source.read_bytes(), before)
        current.write_bytes(b"<svg/>")
        with patch.object(monitor, "analyze", return_value={}) as analyze:
            monitor._analyze_pending([{"job": job, "needsAttention": True}], [job], {})
            analyze.assert_called_once_with(job, "")
        current.unlink()
        self.assertTrue(previous.is_file())
        self.assertIsNone(web_records._screen_path(self.sample(screenshotPath=str(previous))))

    def test_old_path_must_belong_to_the_same_job_and_not_be_a_network_reference(self):
        folder = self.root / "screenshots"
        folder.mkdir()
        (folder / "example.png").write_bytes(b"example")
        for ref in (r"\\host\share\data\screenshots\example.png", "x/data/screenshots/example.png",
                    "../data/screenshots/example.png", "/old/../data/screenshots/example.png",
                    "data/screenshots/other.png", "/old/screenshots/example.png", "/x/data/screenshots/example.png:alt",
                    "file:///data/screenshots/example.png", "https://invalid.example/data/screenshots/example.png"):
            with self.subTest(ref=ref):
                self.assertIsNone(web_records._screen_path(self.sample(screenshotPath=ref)))
        # The isolated suite intentionally disallows creating physical hard links.
        original = Path.stat
        def multiple_links(path, *args, **kwargs):
            info = original(path, *args, **kwargs)
            return Mock(st_nlink=2) if path == folder / "example.png" else info
        with patch.object(Path, "stat", multiple_links):
            self.assertIsNone(web_records._screen_path(self.sample(screenshotPath="data/screenshots/example.png")))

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

    def test_manual_sync_same_id_dedup_recovery_and_reopen(self):
        first = self.sample(remark="第一次定位失败", robotUuid="app")
        second = self.sample(minutes=60, remark="第二次等待超时 令牌：private",
                             robotClientName="bot2", robotUuid="app")
        third = self.sample(minutes=80, message="第三次导出失败", robotUuid="app")
        self.put([first], [{"job": first, "needsAttention": True}])
        client = Mock()
        client.query_job.side_effect = [second, {**second, "updateTime": "2026-10-13 12:00:00"},
                                        third, self.sample(state="finish", minutes=90)]
        with patch.object(monitor, "_board_terminal_sync", return_value={}):
            for expected in (2, 2, 3, 3):
                monitor._sync_with_client(client, {}, None)
                result = WebRecords().handle("timeline", {"id": "example"})
                self.assertEqual(len(result["events"]), expected)
        self.assertEqual([e["summary"] for e in result["events"]],
                         ["第一次定位失败", "第二次等待超时 …", "第三次导出失败"])
        self.assertEqual(result["events"][1]["robot"], "bot2")
        self.assertNotIn("private", str(result))
        self.assertEqual(result["recovery"]["id"], "example")
        item = self.records()["rows"][0]
        self.assertEqual((item["summary"], item["failureCount"], item["mark"]), ("第三次导出失败", 3, "已解决"))
        self.assertEqual(self.records("runs")["rows"][0]["currentState"], "完成")
        self.assertEqual(self.records(q="第一次定位失败")["total"], 1)
        self.assertEqual(self.records(q="第二次等待超时")["total"], 1)
        self.assertEqual(self.api.handle("overview", {})["rows"][0]["failureTime"],
                         int((self.day + timedelta(minutes=50)).timestamp()) * 1000)
        self.assertEqual(storage.read_ndjson("anomalies.ndjson")[0]["job"], first)
        self.assertEqual(len(execution_history.read_history()), 1)
        self.assertNotIn("导出失败", str(execution_history.read_history()))
        client.retry_job.assert_not_called()

    def test_terminal_and_list_detail_do_not_inherit_first_summary_or_duplicate(self):
        first = self.sample(remark="原始报错")
        second = self.sample(minutes=61)
        merged = monitor._merge([first], [second])[0]
        detail = monitor._merge_detail(merged, {**second, "remark": "补充明细"})
        same = terminal_sync.merge_current(detail, {**second, "endTime": second["endTime"] + ".500"}, "now")
        last = terminal_sync.merge_current(same, self.sample(minutes=85), "now")
        self.put([last], [{"job": first, "needsAttention": True}])
        events = self.api.handle("timeline", {"id": "example"})["events"]
        self.assertEqual([e.get("summary") for e in events], ["原始报错", "补充明细", None])
        self.assertEqual(self.records()["rows"][0]["failureCount"], 3)
        self.assertNotIn("原始报错", self.records()["rows"][0]["summary"])

    def test_alternate_messages_survive_same_end_without_inflating_count(self):
        first = self.sample(remark="来自列表的异常")
        detail = self.sample(remark="详情中的错误")
        last = monitor._merge([first], [detail, first, detail, detail])[0]
        self.put([last], [{"job": first, "needsAttention": True}])
        events = self.api.handle("timeline", {"id": "example"})["events"]
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["summary"], "详情中的错误")
        self.assertEqual(events[0]["otherSummaries"], ["来自列表的异常"])
        self.assertEqual(self.records(q="来自列表")["total"], 1)

    def test_late_timestamp_completes_undated_retry_instead_of_counting_again(self):
        first = self.sample(remark="甲")
        active = self.sample(state="running", endTime=None)
        partial = self.sample(remark="乙", startTime=None, endTime=None)
        second = self.sample(minutes=72, remark="乙")
        result = monitor._merge([first], [active, partial, partial, second, second])[0]
        self.assertEqual([e["summary"] for e in result["failureEvents"]], ["甲", "乙"])
        self.assertTrue(result["failureEvents"][1]["end"])
        self.put([result], [{"job": first, "needsAttention": True}])
        self.assertEqual(self.records()["rows"][0]["failureCount"], 2)

    def test_distinct_nonoverlapping_attempts_ending_in_same_second(self):
        first = self.sample(remark="甲", endTime="2026-12-18 10:05:00.100", startTime="2026-12-18 10:00:00")
        second = self.sample(remark="乙", endTime="2026-12-18 10:05:00.900", startTime="2026-12-18 10:05:00.400")
        result = monitor._merge([first], [self.sample(state="running"), second, second])[0]
        self.put([result], [{"job": first, "needsAttention": True}])
        self.assertEqual(self.records()["rows"][0]["failureCount"], 2)

    def test_undated_failure_requires_intervening_active_run(self):
        old = {"jobUuid": "x", "status": "error", "remark": "甲"}
        new = {**old, "remark": "乙"}
        result = monitor._merge([old], [old, {**old, "status": "running"}, new, new])[0]
        self.put([result], [{"job": old, "needsAttention": True}])
        events = self.api.handle("timeline", {"id": "x"})["events"]
        self.assertEqual([item["summary"] for item in events], ["甲", "乙"])

    def test_cross_id_graph_disjoint_named_jobs_and_accepted_only(self):
        jobs = [self.sample(name, minutes=50+i, remark=name+"失败") for i, name in enumerate(("a", "b", "c", "d"))]
        self.put(jobs, [{"job": j, "needsAttention": True} for j in jobs])
        self.assertEqual(self.records()["total"], 4)
        storage.write_json("retry_chains.json", {"a": {"history": [
            {"job_uuid": "a", "new_job_uuid": "b"}, {"job_uuid": "b", "new_job_uuid": "c"},
            {"job_uuid": "c", "new_job_uuid": ""}]}})
        with patch.object(web_records, "iter_executions", side_effect=AssertionError("unneeded full scan")):
            for name in "abc":
                self.assertEqual([e["id"] for e in self.api.handle("timeline", {"id": name})["events"]], list("abc"))
            self.assertEqual(self.records(id="c")["rows"][0]["failureCount"], 3)
            self.assertEqual(self.records(id="d")["rows"][0]["failureCount"], 1)
            self.assertEqual(self.api.handle("timeline", {"id": "missing"})["events"], [])
            self.assertEqual(self.api.handle("timeline", {"id": "a"})["recovery"], None)
        storage.write_json("retry_chains.json", {
            "a": {"history": [{"job_uuid": "a", "new_job_uuid": "b"}]},
            "d": {"history": [{"job_uuid": "d", "new_job_uuid": "b"}]}})
        self.assertEqual(self.records(id="b")["rows"][0]["failureCount"], 1)

    def test_console_failed_child_not_in_cache_is_kept_after_success(self):
        row = {"job": self.sample("root", robotUuid="app"), "needsAttention": True}
        lookup, client = Mock(), Mock()
        lookup.verified_children = {"root": {"early": None}}
        lookup.find.return_value = ({"root": {"jobUuid": "later"}}, "checked")
        client.query_job.return_value = self.sample("later", minutes=80, robotUuid="app",
                                                    remark="再次报错 https://example.invalid/signed")
        for _ in range(2):
            recovery.reconcile_console_retries([row], {}, lookup, client)
        self.assertNotIn("resolved", row)
        self.assertNotIn("signed", str(row))
        client.query_job.return_value = self.sample("later", "finish", minutes=90, robotUuid="app")
        recovery.reconcile_console_retries([row], {}, lookup, client)
        self.put([self.sample("early", minutes=66, robotUuid="app")], [row])
        result = self.api.handle("timeline", {"id": "root"})
        self.assertEqual([e["id"] for e in result["events"]], ["root", "early", "later"])
        self.assertEqual(result["recovery"]["id"], "later")
        self.assertEqual(self.records("runs")["total"], 1)

    def test_legacy_endpoints_recycle_and_manual_resolution(self):
        first = self.sample(remark="首次")
        last = self.sample(minutes=87, remark="最新")
        self.put([last], [{"job": first, "needsAttention": True, "resolved": True,
                            "latestExecution": {"jobUuid": "example", "status": "error", "endTime": last["endTime"]}}])
        item = self.records()["rows"][0]
        for mark in ("回收站", "恢复"):
            item = self.api.handle("mark", {**item, "mark": mark})
            result = self.api.handle("timeline", {"id": "example"})
            self.assertEqual([e.get("summary") for e in result["events"]], ["首次", "最新"])
            self.assertIsNone(result["recovery"])
        self.assertEqual(item["mark"], "已解决")

    def test_screenshots_follow_the_attempt_and_never_expose_paths(self):
        folder = self.root / "screenshots"
        folder.mkdir()
        first = self.sample(remark="首次", screenshotPath=str(folder / "example.png"))
        raw = b"\x89PNG\r\n\x1a\n"
        (folder / "example.png").write_bytes(raw+b"one")
        def store_image(url, key):
            target = folder / (key + ".png")
            target.write_bytes(raw+b"two")
            return str(target)
        client = Mock()
        client.download_screenshot.side_effect = store_image
        second = self.sample(minutes=70, remark="再次", screenshotUrl="https://example.invalid/private")
        saved = monitor._merge_detail(first, second)
        for _ in range(2):
            monitor._capture_retries(client, [saved], [second], {"example"})
        self.assertEqual(client.download_screenshot.call_count, 1)
        self.put([saved], [{"job": first, "needsAttention": True}])
        rows = self.api.handle("timeline", {"id": "example"})["events"]
        self.assertEqual(rows[0]["picture"], "original")
        self.assertNotIn(str(folder), str(rows))
        self.assertNotIn("private", str(rows))
        def get(picture):
            return self.api.handle("screenshot", {"id": "example", "picture": picture})["image"]
        self.assertTrue(get("").endswith(base64.b64encode(raw + b"one").decode()))
        self.assertTrue(get(rows[1]["picture"]).endswith(base64.b64encode(raw + b"two").decode()))
        for invalid in ("../bad", "d"*24):
            with self.assertRaises(ValueError):
                get(invalid)
        item = self.records()["rows"][0]
        self.api.handle("mark", {**item, "mark": "回收站"})
        with self.assertRaises(ValueError):
            get(rows[1]["picture"])
        self.assertNotIn("picture", str(self.api.handle("timeline", {"id": "example"})))

    def test_reject_invalid_filters_and_unknown_actions(self):
        self.put([])
        for bad in ({"limit": 0}, {"offset": -1}, {"slot": 40}, {"date": "abc"}, {"excludeLoop": "yes"},
                    {"date": self.day.date().isoformat(), "slot": 48}, {"view": "raw"}, {"id": ["a"]}):
            with self.assertRaises(ValueError):
                self.api.handle("records", {"view": "runs", **bad})
        with self.assertRaises(ValueError):
            self.api.handle("run_command", {})
