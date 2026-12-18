"""Local timeout review and bounded, credential-free execution evidence cache."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from time import time

from .config import DATA_DIR, env
from .storage import read_json, write_json

REVIEW = "plan_timeout_review.json"
PROMPT = "plan_timeout_prompt.json"
DATABASE = "plan_timeout_history.sqlite3"


def scope():
    base = env("YINGDAO_API_BASE_URL", "https://api.yingdao.com").rstrip("/")
    return sha256((base + "\n" + env("YINGDAO_ACCESS_KEY_ID")).encode()).hexdigest()


def read_review():
    value = read_json(REVIEW, {}, initialize=False)
    if isinstance(value, dict) and value.get("version") == 1 and value.get("scope") == scope():
        plans = value.get("plans")
        if isinstance(plans, dict):
            return plans
    return {}


def save_review(plans):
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
