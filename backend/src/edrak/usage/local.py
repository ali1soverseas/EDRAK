"""What EDRAK's own database knows about a workspace's runs.

This half of the Usage tab works with or without Langfuse: which runs happened, how they ended,
how long they took (review waiting time left out, as on the live run screen), which workers ran,
and the quality scores evaluation/run.py stored.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

import aiosqlite

from edrak.db.util import fetch_all
from edrak.usage.normalize import parse_ts

FINISHED = ("completed", "partial", "failed")
MAX_RUNS = 1000


@dataclass
class LocalRun:
    request_id: str
    title: str
    use_case: Optional[str]
    launched_by: Optional[str]
    status: str
    stage: Optional[str]
    started_at: Optional[datetime]
    completed_at: Optional[datetime]
    paused_ms: int = 0
    brief_id: Optional[str] = None
    source_count: int = 0
    quality: Optional[float] = None
    scores: dict[str, float] = field(default_factory=dict)
    workers: dict[str, str] = field(default_factory=dict)  # worker -> latest status

    @property
    def duration_ms(self) -> Optional[int]:
        if not self.started_at or not self.completed_at:
            return None
        total = int((self.completed_at - self.started_at).total_seconds() * 1000)
        return max(total - self.paused_ms, 0)


def _placeholders(items: list[Any]) -> str:
    return ",".join("?" for _ in items)


async def runs_between(db: aiosqlite.Connection, workspace_id: str, start: str, end: str) -> list[LocalRun]:
    """The workspace's runs that started in [start, end), newest first, with scores and workers."""
    rows = await fetch_all(
        db,
        f"""
        SELECT br.request_id, br.title, br.use_case, br.launched_by,
               r.status, r.current_stage, r.started_at, r.completed_at,
               b.id AS brief_id, COALESCE(b.source_count, 0) AS source_count
        FROM runs r
        JOIN business_requests br ON br.request_id = r.request_id
        LEFT JOIN briefs b ON b.request_id = r.request_id
        WHERE br.workspace_id = ? AND COALESCE(r.started_at, r.created_at) >= ? AND COALESCE(r.started_at, r.created_at) < ?
        ORDER BY COALESCE(r.started_at, r.created_at) DESC
        LIMIT {MAX_RUNS}
        """,
        (workspace_id, start, end),
    )
    runs = [
        LocalRun(
            request_id=row["request_id"], title=row["title"], use_case=row["use_case"],
            launched_by=row["launched_by"], status=row["status"], stage=row["current_stage"],
            started_at=parse_ts(row["started_at"]), completed_at=parse_ts(row["completed_at"]),
            brief_id=row["brief_id"], source_count=int(row["source_count"] or 0),
        )
        for row in rows
    ]
    await _enrich(db, runs)
    return runs


async def run_by_id(db: aiosqlite.Connection, workspace_id: str, request_id: str) -> Optional[LocalRun]:
    rows = await fetch_all(
        db,
        """
        SELECT br.request_id, br.title, br.use_case, br.launched_by,
               COALESCE(r.status, br.status) AS status, r.current_stage, r.started_at, r.completed_at,
               b.id AS brief_id, COALESCE(b.source_count, 0) AS source_count
        FROM business_requests br
        LEFT JOIN runs r ON r.request_id = br.request_id
        LEFT JOIN briefs b ON b.request_id = br.request_id
        WHERE br.workspace_id = ? AND br.request_id = ?
        """,
        (workspace_id, request_id),
    )
    if not rows:
        return None
    row = rows[0]
    run = LocalRun(
        request_id=row["request_id"], title=row["title"], use_case=row["use_case"],
        launched_by=row["launched_by"], status=row["status"], stage=row["current_stage"],
        started_at=parse_ts(row["started_at"]), completed_at=parse_ts(row["completed_at"]),
        brief_id=row["brief_id"], source_count=int(row["source_count"] or 0),
    )
    await _enrich(db, [run])
    return run


async def _enrich(db: aiosqlite.Connection, runs: list[LocalRun]) -> None:
    if not runs:
        return
    by_id = {run.request_id: run for run in runs}
    ids = list(by_id)
    marks = _placeholders(ids)

    for row in await fetch_all(
        db, f"SELECT request_id, metric, value FROM run_evaluations WHERE request_id IN ({marks})", ids,
    ):
        run = by_id[row["request_id"]]
        run.scores[row["metric"]] = float(row["value"])
        if row["metric"] == "quality_score":
            run.quality = float(row["value"])

    for row in await fetch_all(
        db,
        f"""
        SELECT request_id, worker, status FROM worker_results w
        WHERE request_id IN ({marks})
          AND attempt = (SELECT MAX(attempt) FROM worker_results x WHERE x.task_id = w.task_id)
        """,
        ids,
    ):
        by_id[row["request_id"]].workers[row["worker"]] = row["status"]

    for row in await fetch_all(
        db,
        f"SELECT request_id, created_at, decided_at, status FROM run_reviews WHERE request_id IN ({marks})",
        ids,
    ):
        if row["status"] == "pending":
            continue
        start, end = parse_ts(row["created_at"]), parse_ts(row["decided_at"])
        if start and end and end > start:
            by_id[row["request_id"]].paused_ms += int((end - start).total_seconds() * 1000)
