from __future__ import annotations

import argparse
import json
import sys
from datetime import date

from .screenshots import analysis_image
from .codex_ai import analyze, initialize_analysis_session
from .ai_backend import AIUnavailable, test_connection
from .config import load_settings, save_settings
from .monitor import run_scan, sync_pending
from .plan_timeout import ConsoleSession
from .loop_handling import ignore_loop_anomalies
from .retry import manual_retry
from . import statistics
from .terminal_sync import sync_terminal_states
from .record_pages import weekly_page
from .rules import apply_handling_status, apply_handling_status_before, filter_anomaly_view
from .storage import anomaly_transaction, housekeeping, read_json, read_ndjson, restore, recycle, write_ndjson, record_diagnostic

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="strict")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def _print(value) -> None:
    print(json.dumps(value, ensure_ascii=False))


def _find_job(job_uuid: str) -> dict:
    for row in read_json("run_records.json", []):
        if str(row.get("jobUuid")) == job_uuid: return row
    raise RuntimeError("未找到运行记录")


def _main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    scan = sub.add_parser("scan"); scan.add_argument("--force", action="store_true"); scan.add_argument("--no-ai", action="store_true")
    sync = sub.add_parser("sync")
    sync.add_argument("--console-stdin", action="store_true")
    terminal = sub.add_parser("terminal-sync"); terminal.add_argument("--start"); terminal.add_argument("--end")
    loops = sub.add_parser("ignore-loops"); loops.add_argument("--expected")
    sub.add_parser("settings-get")
    sub.add_parser("status")
    stats = sub.add_parser("statistics"); stats.add_argument("--start", required=True); stats.add_argument("--end", required=True); stats.add_argument("--rpa", action="append", default=[])
    sub.add_parser("statistics-rules")
    stats_save = sub.add_parser("statistics-rules-save"); stats_save.add_argument("json")
    stats_clear = sub.add_parser("statistics-cache-clear"); stats_clear.add_argument("--expected")
    save = sub.add_parser("settings-save"); save.add_argument("json")
    sub.add_parser("settings-save-private")
    sub.add_parser("ai-api-test")
    data = sub.add_parser("data"); data.add_argument("--view", choices=("attention", "errors", "all", "recycle"), default="attention")
    data.add_argument("--recent-days", type=int); data.add_argument("--before", default=""); data.add_argument("--since", default="")
    ai = sub.add_parser("analyze"); ai.add_argument("--job", required=True)
    sub.add_parser("ai-session-init")
    retry = sub.add_parser("retry"); retry.add_argument("--job", required=True)
    resolve = sub.add_parser("resolve"); resolve.add_argument("--job", required=True); resolve.add_argument("--value", choices=("true", "false"), default="true")
    handle = sub.add_parser("handle"); handle.add_argument("--job", required=True); handle.add_argument("--value", choices=("pending", "resolved", "ignored"), required=True)
    handle.add_argument("--expected", choices=("pending", "resolved", "ignored"))
    handle.add_argument("--expected-updated-at")
    handle_before = sub.add_parser("handle-before"); handle_before.add_argument("--before", required=True); handle_before.add_argument("--value", choices=("pending", "resolved", "ignored"), required=True)
    trash = sub.add_parser("recycle"); trash.add_argument("--job", required=True)
    back = sub.add_parser("restore"); back.add_argument("--job", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "scan": _print(run_scan(args.force, not args.no_ai))
        elif args.command == "sync":
            if args.console_stdin:
                token = sys.stdin.read(4097)
                if not 0 < len(token) <= 4096:
                    raise ValueError("影刀控制台令牌格式无效")
                console = ConsoleSession(token)
                del token
                try:
                    _print(sync_pending(console=console))
                finally:
                    console.clear()
            else:
                _print(sync_pending())
        elif args.command == "terminal-sync": _print(sync_terminal_states(start=args.start, end=args.end))
        elif args.command == "ignore-loops": _print(ignore_loop_anomalies(args.expected))
        elif args.command == "settings-get": _print(load_settings())
        elif args.command == "statistics": _print(statistics.report(args.start, args.end, args.rpa))
        elif args.command == "statistics-rules": _print(statistics.load_rules())
        elif args.command == "statistics-rules-save": _print(statistics.save_rules(json.loads(args.json)))
        elif args.command == "statistics-cache-clear": _print(statistics.clear_cache(args.expected))
        elif args.command == "status":
            _print({"state": read_json("monitor_state.json", {}), "status": read_json("monitor_status.json", {}),
                    "terminalSync": read_json("terminal_recheck.json", {}).get("summary", {})})
        elif args.command == "settings-save": save_settings(json.loads(args.json)); _print(load_settings())
        elif args.command == "settings-save-private":
            payload = json.load(sys.stdin)
            save_settings(payload["settings"], api_key=payload["key"])
            _print(load_settings())
        elif args.command == "ai-api-test":
            payload = json.load(sys.stdin)
            _print(test_connection(payload["base"], payload["model"], payload["key"]))
        elif args.command == "data":
            housekeeping()
            if args.view == "all": rows = read_json("run_records.json", [])
            elif args.view == "recycle": rows = read_ndjson("recycle_bin.ndjson")
            else:
                rows = read_ndjson("anomalies.ndjson")
                rows = filter_anomaly_view(rows, args.view)
            _print(weekly_page(rows, args.recent_days, args.before, args.since) if args.recent_days else rows)
        elif args.command == "analyze":
            job = _find_job(args.job); result = analyze(job, analysis_image(job))
            with anomaly_transaction():
                rows = read_ndjson("anomalies.ndjson")
                for row in rows:
                    if str(row.get("job", {}).get("jobUuid")) == args.job: row.update({"analysis": result, "aiState": "done", "nextAiAttempt": ""})
                write_ndjson("anomalies.ndjson", rows); _print(result)
        elif args.command == "ai-session-init": _print(initialize_analysis_session())
        elif args.command == "retry": _print(manual_retry(_find_job(args.job), load_settings()))
        elif args.command == "resolve":
            rows = read_ndjson("anomalies.ndjson")
            value = "resolved" if args.value == "true" else "pending"
            if not apply_handling_status(rows, args.job, value): raise RuntimeError("未找到异常记录")
            write_ndjson("anomalies.ndjson", rows); _print({"ok": True})
        elif args.command == "handle":
            rows = read_ndjson("anomalies.ndjson")
            record = next((row for row in rows if str(row.get("job", {}).get("jobUuid")) == args.job), None)
            if record is None: raise RuntimeError("未找到异常记录")
            current = record.get("handlingStatus") or ("resolved" if record.get("resolved") else "pending")
            if (args.expected is not None and current != args.expected) or (args.expected_updated_at is not None and str(record.get("handlingUpdatedAt") or "") != args.expected_updated_at):
                raise RuntimeError("处理方式已被其他操作更新，撤销/重做未执行，请刷新后核对")
            if not apply_handling_status(rows, args.job, args.value): raise RuntimeError("未找到异常记录")
            write_ndjson("anomalies.ndjson", rows); _print({"ok": True, "previousHandlingStatus": current, "handlingUpdatedAt": record["handlingUpdatedAt"]})
        elif args.command == "handle-before":
            rows = read_ndjson("anomalies.ndjson")
            matched, changed = apply_handling_status_before(rows, date.fromisoformat(args.before), args.value)
            write_ndjson("anomalies.ndjson", rows); _print({"ok": True, "matched": matched, "changed": changed})
        elif args.command == "recycle":
            rows = read_ndjson("anomalies.ndjson"); found = next((x for x in rows if str(x.get("job", {}).get("jobUuid")) == args.job), None)
            if not found: raise RuntimeError("未找到异常记录")
            recycle(found); write_ndjson("anomalies.ndjson", [x for x in rows if str(x.get("job", {}).get("jobUuid")) != args.job]); _print({"ok": True})
        elif args.command == "restore": _print({"ok": restore(args.job)})
        return 0
    except Exception as exc:
        reference = record_diagnostic("cli:" + args.command, exc)
        if args.command in {"settings-save-private", "ai-api-test"} and not isinstance(exc, AIUnavailable):
            message = "无法完成 AI 设置操作，请检查输入或本地配置文件"
        else:
            message = str(exc)
        message += f"（诊断编号：{reference}）" if reference else ""
        _print({"ok": False, "error": message}); return 1


def main(argv=None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments and arguments[0] in {"handle", "handle-before", "resolve", "recycle", "restore"}:
        try:
            with anomaly_transaction():
                return _main(arguments)
        except Exception as exc:
            reference = record_diagnostic("cli:handling_lock", exc)
            message = "异常状态保存失败，请稍后重试" + (f"（诊断编号：{reference}）" if reference else "")
            _print({"ok": False, "error": message})
            return 1
    return _main(arguments)


if __name__ == "__main__": sys.exit(main())
