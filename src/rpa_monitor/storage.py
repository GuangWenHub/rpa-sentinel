from __future__ import annotations

from contextlib import contextmanager
import threading
import json
import os
import tempfile
import time
import traceback
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable
from .config import DATA_DIR, ensure_layout

WRITE_RETRY_SECONDS = 3.0


def record_diagnostic(source: str, error: BaseException) -> str:
    """Save error codes and frame locations only, never messages or local values."""
    reference = uuid.uuid4().hex[:12]
    entry = {
        "id": reference, "at": datetime.now().astimezone().isoformat(),
        "source": source, "errorType": type(error).__name__,
        "errno": getattr(error, "errno", None), "winerror": getattr(error, "winerror", None),
        "frames": [{"file": Path(f.filename).name, "line": f.lineno, "function": f.name}
                   for f in traceback.extract_tb(error.__traceback__)],
    }
    if source.startswith("plan-timeout:"):
        code = str(getattr(error, "code", ""))
        if code.isascii() and code.removeprefix("-").isdecimal() and len(code) <= 13:
            entry["responseCode"] = code
    try:
        with (DATA_DIR / "operation_errors.ndjson").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        return ""
    return reference


def _atomic_write_text(path: Path, text: str) -> None:
    """使用唯一临时文件写入，避免多个子进程争用同一 .tmp 文件。"""
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
            delete=False,
        ) as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
            temp_path = Path(stream.name)
        deadline = time.monotonic() + WRITE_RETRY_SECONDS
        delay = 0.05
        while True:
            try:
                os.replace(temp_path, path)
                temp_path = None
                return
            except PermissionError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                time.sleep(min(delay, remaining))
                delay = min(0.2, delay * 2)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def read_json(name: str, default, *, initialize=True):
    if initialize:
        ensure_layout()
    path = DATA_DIR / name
    try: return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception: return default


def write_json(name: str, value, *, initialize=True) -> None:
    if initialize:
        ensure_layout()
    else:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / name
    if name == "run_records.json":
        from .execution_history import persist_history
        with anomaly_transaction():
            persist_history([*read_json(name, []), *value], [*read_ndjson("anomalies.ndjson"), *read_ndjson("recycle_bin.ndjson")])
            _atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2))
        return
    _atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2))


def read_ndjson(name: str, *, initialize=True) -> list[dict]:
    if initialize:
        ensure_layout()
    path = DATA_DIR / name
    rows: list[dict] = []
    if not path.exists(): return rows
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        try: rows.append(json.loads(line))
        except Exception: continue
    return rows


def write_ndjson(name: str, rows: Iterable[dict]) -> None:
    ensure_layout(); path = DATA_DIR / name
    if name in ("anomalies.ndjson", "recycle_bin.ndjson"):
        from .execution_history import persist_history
        rows = list(rows)
        with anomaly_transaction():
            persist_history((), [*read_ndjson(name), *rows])
            text = "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
            _atomic_write_text(path, text + ("\n" if text else ""))
        return
    text = "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
    _atomic_write_text(path, text + ("\n" if text else ""))


def append_ndjson(name: str, row: dict) -> None:
    ensure_layout(); path = DATA_DIR / name
    with path.open("a", encoding="utf-8") as stream: stream.write(json.dumps(row, ensure_ascii=False) + "\n")


def recycle(row: dict) -> None:
    value = dict(row); value["recycledAt"] = datetime.now().astimezone().isoformat()
    append_ndjson("recycle_bin.ndjson", value)


def restore(job_uuid: str) -> bool:
    rows = read_ndjson("recycle_bin.ndjson"); found = next((x for x in rows if str(x.get("job", {}).get("jobUuid")) == job_uuid), None)
    if not found: return False
    append_ndjson("anomalies.ndjson", found); write_ndjson("recycle_bin.ndjson", [x for x in rows if str(x.get("job", {}).get("jobUuid")) != job_uuid]); return True


def _housekeeping() -> dict:
    """异常保留30天；回收站中的记录保留2天。"""
    now = datetime.now().astimezone(); archive_before = now - timedelta(days=30); purge_before = now - timedelta(days=2)
    def parsed(raw: str):
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return value.astimezone() if value.tzinfo else value.replace(tzinfo=now.tzinfo)
    anomalies = read_ndjson("anomalies.ndjson"); kept, moved = [], []
    for row in anomalies:
        raw = str(row.get("job", {}).get("triggerTime") or row.get("firstSeenAt") or "")
        try: old = parsed(raw) < archive_before
        except Exception: old = False
        if old:
            value = dict(row); value["recycledAt"] = now.isoformat(); value["recycleReason"] = "历史异常超过30天"
            moved.append(value)
        else: kept.append(row)
    recycle_rows = read_ndjson("recycle_bin.ndjson") + moved; retained = []
    for row in recycle_rows:
        try: expired = parsed(str(row.get("recycledAt", ""))) < purge_before
        except Exception: expired = False
        if not expired: retained.append(row)
    if moved: write_ndjson("anomalies.ndjson", kept)
    write_ndjson("recycle_bin.ndjson", retained)
    return {"archived": len(moved), "purged": len(recycle_rows) - len(retained)}


_state_lock = threading.RLock()
_lock_depth = threading.local()
_operation_depth = threading.local()


@contextmanager
def operation_lock(name: str, *, wait_seconds: float = 0):
    """Cross-process lease with bounded, opt-in waiting."""
    if name not in {"execution_sync", "plan_timeout_batches"}: raise ValueError("Unknown operation lock")
    held = getattr(_operation_depth, "held", frozenset())
    if name in held:
        yield True
        return
    ensure_layout()
    with (DATA_DIR / ("." + name + ".lock")).open("a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if not stream.tell(): stream.write(b"0"); stream.flush()
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    yield False
                    return
                time.sleep(min(0.25, remaining))
        _operation_depth.held = held | {name}
        try: yield True
        finally:
            _operation_depth.held = held
            stream.seek(0)
            if os.name == "nt": msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else: fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


@contextmanager
def anomaly_transaction():
    """Serialize read/modify/write across CLI processes, with same-thread nesting."""
    with _state_lock:
        depth = getattr(_lock_depth, "value", 0)
        if depth:
            _lock_depth.value = depth + 1
            try:
                yield
            finally:
                _lock_depth.value = depth
            return
        ensure_layout()
        with (DATA_DIR / ".anomalies.lock").open("a+b") as stream:
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            deadline = time.monotonic() + 10
            while True:
                try:
                    stream.seek(0)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise TimeoutError("异常状态正在保存，请稍后重试")
                    time.sleep(0.05)
            _lock_depth.value = 1
            try:
                yield
            finally:
                _lock_depth.value = 0
                stream.seek(0)
                if os.name == "nt":
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def housekeeping() -> dict:
    with anomaly_transaction():
        return _housekeeping()
