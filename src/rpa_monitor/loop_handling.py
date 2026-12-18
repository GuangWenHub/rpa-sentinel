"""Atomic local batch handling with a confirmation-time revision check."""
import hashlib
import json
from datetime import datetime

from .config import load_settings
from .rules import is_loop_task, task_name
from .storage import anomaly_transaction, read_ndjson, write_ndjson


def ignore_loop_anomalies(expected: str | None = None) -> dict:
    with anomaly_transaction():
        loop_task_names = load_settings()["loop_task_names"]
        rows = read_ndjson("anomalies.ndjson")
        recycled = {str(r.get("job", {}).get("jobUuid")) for r in read_ndjson("recycle_bin.ndjson")}
        candidates = [r for r in rows if r.get("job", {}).get("jobUuid")
                      and str(r["job"]["jobUuid"]) not in recycled
                      and is_loop_task(task_name(r.get("job", {})), loop_task_names) and not r.get("resolved")
                      and r.get("handlingStatus") in (None, "", "pending")]
        versions = sorted((str(r["job"]["jobUuid"]), str(r.get("handlingStatus") or ""), str(r.get("handlingUpdatedAt") or "")) for r in candidates)
        revision = hashlib.sha256(json.dumps(versions, ensure_ascii=False).encode("utf-8")).hexdigest()
        if expected is None:
            return {"ok": True, "count": len(candidates), "revision": revision}
        if expected != revision:
            raise RuntimeError("循环异常记录已变化，本次未修改，请重新点击并核对数量")
        now = datetime.now().astimezone().isoformat()
        for record in candidates:
            record.update({"handlingStatus": "ignored", "resolved": False, "handlingUpdatedAt": now})
        if candidates:
            write_ndjson("anomalies.ndjson", rows)
        return {"ok": True, "changed": len(candidates)}
