"""Rebuild the graph projection of the competitor knowledge base from SQLite.

SQLite (competitor_kb.profile) is the source of truth. Run this after wiping Neo4j, after changing
graph/ingestion/kb_profiles.py, or to backfill profiles built before the graph sync existed.

    python scripts/sync_competitor_kb_to_graph.py            # every ready/partial profile
    python scripts/sync_competitor_kb_to_graph.py --dry-run  # count the facts, write nothing
    python scripts/sync_competitor_kb_to_graph.py --kb-key jumia.com.eg
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root / "backend" / "src"))

from edrak.db.connection import get_db  # noqa: E402
from edrak.db.repositories import competitor_kb as kb_repo  # noqa: E402
from edrak.graph.connection import get_connection  # noqa: E402
from edrak.graph.entities import now_iso  # noqa: E402
from edrak.graph.ingestion.kb_profiles import profile_facts, sync_kb_profile  # noqa: E402


async def record(outcomes: dict[str, dict]) -> None:
    """Store each outcome on its profile (graph_sync), as a build does."""
    async with get_db() as db:
        for kb_key, outcome in outcomes.items():
            await kb_repo.set_graph_sync(db, kb_key, outcome)
        await db.commit()


async def load(kb_key: str | None) -> list[dict]:
    async with get_db() as db:
        if kb_key:
            kb = await kb_repo.get_kb(db, kb_key)
            return [kb] if kb else []
        return await kb_repo.list_kbs(db)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--kb-key", help="Sync only this profile")
    parser.add_argument("--dry-run", action="store_true", help="Count facts per profile; do not touch Neo4j")
    args = parser.parse_args()

    kbs = asyncio.run(load(args.kb_key))
    if not kbs:
        print("No stored competitor profiles to sync.")
        return 0

    conn = None
    if not args.dry_run:
        conn = get_connection()
        if not conn.available():
            print("Neo4j is not reachable (or GRAPH_ENABLED=false); nothing written.", file=sys.stderr)
            return 1
        conn.apply_schema()

    total = 0
    outcomes: dict[str, dict] = {}
    for kb in kbs:
        if args.dry_run:
            n = len(profile_facts(kb["kb_key"], kb["name"], kb["profile"]))
            print(f"{kb['kb_key']:<40} {kb['name']:<30} {n:>4} facts")
        else:
            domain = kb.get("website_domain")
            try:
                result = sync_kb_profile(conn, kb["kb_key"], kb["name"], kb["profile"], f"https://{domain}" if domain else None)
            except Exception as exc:  # noqa: BLE001 - report and carry on with the next profile
                outcomes[kb["kb_key"]] = {"status": "failed", "reason": f"{type(exc).__name__}: {exc}"[:300], "at": now_iso()}
                print(f"{kb['kb_key']:<40} FAILED: {exc}", file=sys.stderr)
                continue
            n = result["facts"]
            if result.get("superseded_by"):
                outcomes[kb["kb_key"]] = {"status": "superseded", **result, "at": now_iso()}
                print(f"{kb['kb_key']:<40} skipped: replaced by {result['superseded_by']}")
                continue
            outcomes[kb["kb_key"]] = {"status": "indexed", **result, "at": now_iso()}
            note = f" (removed {', '.join(result['superseded'])})" if result.get("superseded") else ""
            print(f"{kb['kb_key']:<40} -> Company {result['company_id']:<30} {n:>4} facts{note}")
        total += n
    if outcomes:
        asyncio.run(record(outcomes))
    print(f"{'Would write' if args.dry_run else 'Wrote'} {total} facts for {len(kbs)} profile(s).")
    if any(o["status"] == "failed" for o in outcomes.values()):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
