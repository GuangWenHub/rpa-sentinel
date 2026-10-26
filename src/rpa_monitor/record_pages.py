from __future__ import annotations

from datetime import datetime, timedelta


def _time(value: str, zone) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(zone) if parsed.tzinfo else parsed.replace(tzinfo=zone)


def weekly_page(records: list[dict], days: int = 7, before: str = "", since: str = "", now: datetime | None = None) -> dict:
    """Page local records by time; retention and inspection ranges stay unchanged."""
    now = now or datetime.now().astimezone()
    end = _time(before, now.tzinfo) if before else now
    begin = _time(since, now.tzinfo) if since else end - timedelta(days=days)
    if days < 1 or begin >= end:
        raise ValueError("无效的记录时间范围")
    selected, older = [], False
    for record in records:
        job = record.get("job", record)
        raw = str(job.get("triggerTime") or record.get("firstSeenAt") or "")
        try:
            occurred = _time(raw, now.tzinfo)
        except (TypeError, ValueError):
            # Undated records remain visible on the first page for manual review.
            if not before:
                selected.append(record)
            continue
        if occurred < begin:
            older = True
        elif occurred < end or (not before and occurred == end):
            selected.append(record)
    selected.sort(key=lambda record: str(record.get("job", record).get("triggerTime") or record.get("firstSeenAt") or ""), reverse=True)
    return {"rows": selected, "hasMore": older, "nextBefore": begin.isoformat(), "begin": begin.isoformat(), "end": end.isoformat()}
