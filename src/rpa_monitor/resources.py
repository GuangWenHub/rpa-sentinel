"""Small process-only samples, independent of browser traffic and patrol results."""
from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing, contextmanager

from . import storage

# Selected hours -> width of a chart bucket, in seconds. Totals use raw samples.
WINDOWS = {1: 30, 6: 150, 24: 600, 168: 3600}
RETENTION = 7 * 86400
PERIOD = 30


@contextmanager
def _database(timeout):
    # The short writer timeout keeps the patrol loop responsive even during maintenance.
    with closing(sqlite3.connect(storage.DATA_DIR / "web_views.sqlite3", timeout=timeout)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS resource_samples (
            scope TEXT NOT NULL, stamp INTEGER NOT NULL, cpu REAL, memory REAL,
            PRIMARY KEY(scope,stamp)) WITHOUT ROWID""")
        db.execute("CREATE INDEX IF NOT EXISTS resource_expiry ON resource_samples(stamp)")
        yield db


def record(scope, stamp, cpu, memory):
    with _database(0.08) as db:
        db.execute("INSERT OR REPLACE INTO resource_samples VALUES(?,?,?,?)", (scope, stamp, cpu, memory))
        db.execute("DELETE FROM resource_samples WHERE stamp<=?", (stamp - RETENTION,))


def _summary(samples, start, step):
    if not samples:
        return {"count": 0, "points": []}
    peak_at, peak = max(samples, key=lambda item: item[1])
    points = []
    total = 0
    for stamp, value in samples:
        bucket = (stamp - start - 1) // step
        if not points or points[-1]["bucket"] != bucket:
            points.append({"bucket": bucket, "first": stamp, "count": 0, "peak": value, "sum": 0})
        point = points[-1]
        point["last"] = stamp
        point["count"] += 1
        point["sum"] += value
        point["peak"] = max(point["peak"], value)
        total += value
    for point in points:
        point["average"] = round(point.pop("sum") / point["count"], 4)
    return {"count": len(samples), "peak": peak, "peakAt": peak_at,
            "average": round(total / len(samples), 4), "points": points}


def history(scope, hours):
    if type(hours) is not int or hours not in WINDOWS:
        raise ValueError("请选择有效的资源统计时段")
    end = int(time.time())
    start = end - hours * 3600
    step = WINDOWS[hours]
    with _database(1) as db:
        rows = db.execute("""SELECT stamp,cpu,memory FROM resource_samples
            WHERE scope=? AND stamp>? AND stamp<=? ORDER BY stamp""", (scope, start, end)).fetchall()
    return {"start": start, "end": end, "step": step,
            "cpu": _summary([(t, c) for t, c, _ in rows if c is not None], start, step),
            "memory": _summary([(t, m) for t, _, m in rows if m is not None], start, step)}


class Sampler:
    """Only the helper scheduler writes. No catch-up samples after sleep or restart."""
    def __init__(self):
        self.previous = None
        self.stamp = 0
        self.problem = ""

    def tick(self, scope, rss):
        now = time.monotonic()
        if self.previous and now - self.previous[0] < PERIOD:
            return
        stamp = int(time.time())
        used = time.process_time()
        cpu = None
        if self.previous:
            last, before, wall, owner = self.previous
            elapsed = now - last
            if owner == scope and elapsed <= 90 and abs(stamp - wall - elapsed) < 5 and used >= before:
                cpu = round(100 * (used - before) / elapsed / (os.cpu_count() or 1), 4)
        self.previous = (now, used, stamp, scope)
        try:
            memory = rss()
            record(scope, stamp, cpu, memory)
            self.problem = "" if memory is not None else "本次未读取到工作集内存。"
        except Exception:
            self.problem = "本次资源采样保存失败，将在下次采样时重试。"
        self.stamp = stamp
