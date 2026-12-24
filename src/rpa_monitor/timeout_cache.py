"""Local timeout review and bounded, credential-free execution evidence cache."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from time import time
from threading import RLock
import zlib

from . import storage
from .config import AUTOMATION_DIR, DATA_DIR, env
from .storage import read_json, write_json

SALVAGE = "plan_timeout_salvage.json"
REVIEW = "plan_timeout_review.json"
PROMPT = "plan_timeout_prompt.json"
DATABASE = "plan_timeout_history.sqlite3"
_REVISIONS = "plan_timeout_revisions.sqlite3"
_review_lock = RLock()


def scope():
    base = env("YINGDAO_API_BASE_URL", "https://api.yingdao.com").rstrip("/")
    return sha256((base + "\n" + env("YINGDAO_ACCESS_KEY_ID")).encode()).hexdigest()


def _fixture(plans):
    # A test must patch storage.DATA_DIR before using synthetic plan identifiers.
    return bool(storage.DATA_DIR.resolve() == (AUTOMATION_DIR / "data").resolve()
                and ("test-plan" in plans or set(plans) == {"disabled"}))


def read_review():
    value = read_json(REVIEW, {}, initialize=False)
    if isinstance(value, dict) and value.get("version") == 1 and value.get("scope") == scope():
        plans = value.get("plans")
        if isinstance(plans, dict) and not _fixture(plans):
            return plans
    return {}


def _preserve_previous(path):
    """Save the previous valid draft before replacing it. On failure, leave it untouched."""
    if not path.is_file():
        return
    raw = path.read_bytes()
    previous = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(previous, dict) or not isinstance(previous.get("plans"), dict):
        raise ValueError("原计划草稿无法解析，请先检查文件。")
    if _fixture(previous["plans"]) or not previous["plans"]:
        return
    if previous.get("version") != 1 or not isinstance(previous.get("scope"), str):
        raise ValueError("计划草稿版本无法识别，已停止覆盖。")
    tenant = previous["scope"]
    stamp = path.stat().st_mtime_ns
    with closing(sqlite3.connect(path.parent / _REVISIONS)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS revisions (scope TEXT,stamp INTEGER,digest TEXT,body BLOB,"
                   " PRIMARY KEY(scope,digest))")
        db.execute("INSERT OR REPLACE INTO revisions VALUES(?,?,?,?)",
                   (tenant, stamp, sha256(raw).hexdigest(), zlib.compress(raw, 1)))
        # Retain 3 recent saves plus the last observed version for each of 7 days.
        db.execute("""DELETE FROM revisions WHERE scope=? AND stamp NOT IN (
            SELECT stamp FROM revisions WHERE scope=? ORDER BY stamp DESC LIMIT 3
        ) AND stamp NOT IN (
            SELECT MAX(stamp) FROM revisions WHERE scope=? GROUP BY stamp/86400000000000
            ORDER BY MAX(stamp) DESC LIMIT 7
        )""", (tenant, tenant, tenant))


def save_review(plans):
    if _fixture(plans):
        raise ValueError("禁止向正式草稿保存测试计划。")
    with _review_lock:
        try:
            _preserve_previous(storage.DATA_DIR / REVIEW)
        except sqlite3.Error as exc:
            raise OSError("无法备份原计划草稿，未覆盖原文件") from exc
        write_json(REVIEW, {"version": 1, "scope": scope(), "plans": plans}, initialize=False)


def custom_prompt():
    value = read_json(PROMPT, {}, initialize=False)
    text = value.get("text") if isinstance(value, dict) else None
    return text[:4000] if isinstance(text, str) else ""


def save_prompt(value):
    if len(value) > 4000:
        raise ValueError("提示词最多 4000 个字符")
    write_json(PROMPT, {"text": value.strip()}, initialize=False)


class EvidenceCache:
    def __init__(self):
        self.scope = scope()
        self.writes = {}

    def _connect(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(DATA_DIR / DATABASE, timeout=2)
        db.execute("CREATE TABLE IF NOT EXISTS evidence ("
                   "scope TEXT, kind TEXT, key TEXT, saved REAL, payload TEXT, "
                   "PRIMARY KEY (scope, kind, key))")
        return db

    def get(self, kind, key, ttl):
        try:
            with closing(self._connect()) as db:
                row = db.execute("SELECT payload FROM evidence WHERE scope=? AND kind=? AND key=? AND saved>=?",
                                 (self.scope, kind, key, time() - ttl)).fetchone()
            return json.loads(row[0]) if row else None
        except (OSError, sqlite3.Error, ValueError):
            return None

    def put(self, kind, key, value):
        try:
            data = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            if kind != "checkpoint" and len(data.encode("utf-8")) > 12_000_000:
                return False
            with closing(self._connect()) as db, db:
                db.execute("INSERT OR REPLACE INTO evidence VALUES (?,?,?,?,?)",
                           (self.scope, kind, key, time(), data))
                writes = self.writes.get(kind, 0)
                if writes % 64 == 0:
                    db.execute("DELETE FROM evidence WHERE scope=? AND kind=? AND saved<?",
                               (self.scope, kind, time() - 14 * 86400))
                    limit = {"window": 160, "job_list": 48, "checkpoint": 8, "partial": 8}.get(kind, 10000)
                    db.execute("DELETE FROM evidence WHERE rowid IN "
                               "(SELECT rowid FROM evidence WHERE scope=? AND kind=? ORDER BY saved DESC LIMIT -1 OFFSET ?)",
                               (self.scope, kind, limit))
                self.writes[kind] = writes + 1
            return True
        except (OSError, sqlite3.Error, ValueError):
            # A cache failure must not turn a successful historical read into an error.
            return False
