"""One-off recovery of a completed timeout scan from the local evidence store.

Run with PYTHONPATH=src. Read-only inputs. Never restore active drafts, schedule
configuration, approvals or checkbox states. A verified, separate report can be
written once with --save. Other database layouts and ambiguous snapshots fail
closed. No browser, network, model invocation or service startup is involved.
"""
from collections import defaultdict
from contextlib import closing
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
import argparse
import json
import math
import re
import sqlite3

from rpa_monitor.timeout_batch import Target
from rpa_monitor.timeout_cache import DATABASE, SALVAGE
from rpa_monitor.timeout_suggestions import (
    OBSERVATIONS, Sample, Suggestion, _analysis_key, _has_retry, formula, moment,
)


def require(valid):
    if not valid:
        raise ValueError("历史缓存与可恢复的完整检查点不一致，未生成结果。")


def checkpoint(raw, end):
    """Accept only one recognizable v2 checkpoint chain in an unchanged 4 KiB image."""
    require(raw[:16] == b"SQLite format 3\x00" and len(raw) % 4096 == 0)
    require(int.from_bytes(raw[16:18], "big") == 4096 and raw[20] == 0)
    require(set(re.findall(rb'"as_of":"([^"]+)"', raw)) == {end.isoformat().encode()})

    def page(n):
        require(1 <= n <= len(raw) // 4096)
        return raw[4096*(n-1):4096*n]

    def integer(data, i):
        return int.from_bytes(data[i:i+4], "big")

    free, trunks = set(), set()
    head = integer(raw, 32)
    while head:
        require(head not in trunks)
        trunks.add(head)
        block = page(head)
        count = integer(block, 4)
        require(count <= 1022)
        free.update(integer(block, 8+4*i) for i in range(count))
        head = integer(block, 0)
    require(not free & trunks and len(free) + len(trunks) == integer(raw, 36))
    links = {n: integer(page(n), 0) for n in free}
    snapshots = []
    for head in free - set(links.values()):
        seen, parts = set(), []
        while head in links:
            require(head not in seen)
            seen.add(head)
            parts.append(page(head)[4:])
            head = links[head]
        chain = b"".join(parts)
        if b'"accepted_jobs":' in chain and b'"excluded":' in chain and b'"samples":' in chain:
            snapshots.append(chain)
    require(len(snapshots) == 1)
    decoder = json.JSONDecoder()

    def extract(name):
        marker = b'"'+name.encode()+b'":'
        require(snapshots[0].count(marker) == 1)
        return decoder.raw_decode(snapshots[0].split(marker, 1)[1].decode("utf-8"))[0]

    accepted, excluded = extract("accepted_jobs"), extract("excluded")
    require(isinstance(accepted, list) and len(accepted) == len(set(accepted)))
    require(isinstance(excluded, dict))
    # Only whole, independently decodable arrays can cross-check reconstructed groups.
    intact = set()
    for head in free - set(links.values()):
        seen, parts = set(), []
        while head in links:
            require(head not in seen)
            seen.add(head)
            parts.append(page(head)[4:])
            head = links[head]
        text = b"".join(parts).decode("utf-8", errors="replace")
        for hit in re.finditer(r'\[\["[0-9a-f-]{36}","[0-9a-f-]{36}","\d{4}-', text):
            try:
                group, _ = decoder.raw_decode(text, hit.start())
            except ValueError:
                continue
            intact.add(tuple(sorted(tuple(row) for row in group)))
    require(intact)
    return accepted, excluded, intact


def recover(folder):
    def load(name, fallback=None):
        p = folder / name
        return json.loads(p.read_text(encoding="utf-8-sig")) if p.is_file() else fallback

    file = folder / DATABASE
    require(file.is_file() and not any(Path(str(file)+ext).exists() for ext in ("-wal", "-journal")))
    raw = file.read_bytes()
    observations = load(OBSERVATIONS)
    settings = {k: v for k, v in load("settings.json", {}).items()
                if k in ("ai_backend", "ai_api_model", "ai_api_base_url", "codex_model")}
    prompt = load("plan_timeout_prompt.json", {}).get("text", "")
    jobs, tasks, links, windows = {}, {}, {}, []
    with closing(sqlite3.connect(file.resolve().as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
        require(db.execute("PRAGMA quick_check").fetchone() == ("ok",))
        scopes = db.execute("SELECT DISTINCT scope FROM evidence").fetchall()
        require(len(scopes) == 1)
        require(db.execute("SELECT payload FROM evidence WHERE kind='checkpoint'").fetchall() == [("null",)])
        cache = {k: json.loads(value) for k, value in db.execute(
            "SELECT key,payload FROM evidence WHERE kind='analysis'")}
        for key, payload in db.execute("SELECT key,payload FROM evidence WHERE kind IN ('partial','window') ORDER BY saved"):
            version, start, end, included = json.loads(key)
            if version != "console-history-v2":
                continue
            require(included is True)
            windows.append((moment(start), moment(end)))
            js, ts, children = json.loads(payload)
            jobs.update(js)
            tasks.update((t["taskUuid"], t) for t in ts)
            links.update(children)
    windows.sort()
    end = windows[-1][1]
    require(windows[0][0] == end-timedelta(days=90))
    require(all(a[1] == b[0] for a, b in zip(windows, windows[1:])))
    accepted, excluded, intact = checkpoint(raw, end)
    scenes, groups = defaultdict(list), defaultdict(list)
    for job in accepted:
        j = jobs[job]
        require(j["jobUuid"] == job and not j.get("firstFailure") and not _has_retry(j) and j["status"] == "finish")
        scenes[j["sceneInstUuid"]].append(j)
    for sid, items in scenes.items():
        t = tasks[sid]
        pid = t["sourceUuid"]
        trigger = moment(t["createTime"])
        require(t["sourceType"] in ("period", "timer") and t["status"] == "finish" and not _has_retry(t))
        require(moment(observations[pid]["since"]) <= trigger <= end)
        require(len(items) == len({j["robotUuid"] for j in items}))
        require({(j["jobUuid"],j["robotUuid"]) for j in items} ==
                {(j["jobUuid"],j["robotUuid"]) for j in links[sid]})
        require(all(trigger <= moment(j["startTime"]) < moment(j["endTime"]) <= end for j in items))
        verified = math.ceil(max(moment(j["endTime"]) for j in items).timestamp()*1000)
        first = min(items, key=lambda j: moment(j["startTime"]))
        groups[pid, ""].append(Sample(sid, first["jobUuid"], trigger, trigger, moment(first["startTime"]), verified))
        for j in items:
            groups[pid, j["robotUuid"]].append(Sample(sid, j["jobUuid"], trigger,
                                                      moment(j["startTime"]), moment(j["endTime"]), verified))

    records, matched, check = [], set(), set()
    for (pid, app), samples in sorted(groups.items()):
        samples.sort(key=lambda s: s.triggered, reverse=True)
        recent = [s for s in samples if s.triggered >= end - timedelta(days=30)]
        days = 30 if len(recent) >= 5 else 90
        if days == 30:
            samples = recent
        packed = [(s.scene, s.job, s.triggered.isoformat(), s.start.isoformat(),
                   s.end.isoformat(), s.verified_at) for s in samples]
        check.add(tuple(sorted(packed)))
        name = tasks[samples[0].scene]["taskName"]
        value = formula(samples, wait=not app) if len(samples) >= 5 else None
        require(value is None or 0 < value <= 15840)
        record = {"plan": pid, "app": app, "name": name, "samples": packed, "days": days,
                  "formula": value, "excluded": excluded.get(pid, {}), "basis": observations[pid]["critical"]}
        if not app and value:
            result = Suggestion(value, samples, days, "", record["excluded"], end)
            signature = _analysis_key(Target(pid), {"name": name}, "最大等待时间", result, settings, prompt)
            require(signature in cache and signature not in matched)
            record["key"] = signature
            matched.add(signature)
        records.append(record)
    require(intact <= check and len(intact) >= len(check)*0.75)
    require(len(cache) == sum(bool(r["formula"]) for r in records))
    require(len(matched) > 0)
    require(sha256(raw).digest() == sha256(file.read_bytes()).digest())
    return {"scope": scopes[0][0], "version": 1, "asOf": end.isoformat(),
            "scenes": len(scenes), "jobs": len(accepted), "checked": len(intact),
            "records": records, "analysis": cache}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=Path(__file__).resolve().parents[1]/"data")
    parser.add_argument("--save", action="store_true")
    args = parser.parse_args()
    data = recover(args.folder)
    rows = data["records"]
    print("核验", data["scenes"], "次触发", data["jobs"], "次执行", data["checked"], "组完整样本")
    print("计划", len({r["plan"] for r in rows}), "字段", len(rows),
          "公式", sum(bool(r["formula"]) for r in rows), "AI 完全匹配", sum("key" in r for r in rows))
    if args.save:
        path = args.folder / SALVAGE
        with path.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, separators=(",", ":"))
        require(json.loads(path.read_text(encoding="utf-8")) == json.loads(json.dumps(data)))
        print("只读报告已保存并回读。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, IndexError, sqlite3.Error) as exc:
        raise SystemExit(f"无法核验恢复数据（{type(exc).__name__}）。请检查离线副本和报告路径。") from None
