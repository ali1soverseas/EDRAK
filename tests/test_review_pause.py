"""Checkpoint-2 time is not run time."""

import asyncio

import aiosqlite

from edrak.db.repositories.runs import review_pause


async def _pause(rows):
    async with aiosqlite.connect(":memory:") as db:
        db.row_factory = aiosqlite.Row
        await db.execute(
            "CREATE TABLE run_reviews (request_id text, round integer, status text, created_at text, decided_at text)"
        )
        await db.executemany(
            "INSERT INTO run_reviews (request_id, round, status, created_at, decided_at) VALUES ('r1', ?, ?, ?, ?)",
            rows,
        )
        return await review_pause(db, "r1")


def test_decided_reviews_add_up_and_an_open_one_reports_its_start():
    closed, since = asyncio.run(_pause([
        (1, "resolved", "2026-12-06T10:00:00.000Z", "2026-12-06T10:02:30.000Z"),
        (2, "resolved", "2026-12-06T10:10:00.000Z", "2026-12-06T10:10:30.500Z"),
        (3, "pending", "2026-12-06T10:20:00.000Z", None),
    ]))
    assert closed == 150_000 + 30_500
    assert since == "2026-12-06T10:20:00.000Z"


def test_no_reviews_means_no_pause():
    assert asyncio.run(_pause([])) == (0, None)
