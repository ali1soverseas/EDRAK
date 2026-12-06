"""Fill or refresh preference_tags on decisions whose tags are missing or older than TAGS_VERSION.

Options come from the locked brief snapshot, then from the current brief, and their tags
are recomputed. The stored rationale is never read as the user's reason: a decision made
by approving an action plan stores generated plan text there. Reason tags already saved
were taken from what the user typed, so they are kept as they are.

Run with --dry-run to see what would change.
"""

from __future__ import annotations

import argparse
import sqlite3

from edrak.DecisionAnalysis.personalization import TAGS_VERSION, brief_focus, tag_decision
from edrak.db.connection import get_db_path, init_db
from edrak.db.util import dumps, loads


def main(argv: list[str] | None = None) -> None:
    import asyncio

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="Print the changes without saving them.")
    args = parser.parse_args(argv)

    asyncio.run(init_db())
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """SELECT d.id, d.option_label, d.preference_tags, s.brief_content, b.document
           FROM decisions d
           JOIN briefs b ON b.id = d.brief_id
           LEFT JOIN evidence_snapshots s ON s.decision_id = d.id
           WHERE d.preference_tags IS NULL
              OR coalesce(json_extract(d.preference_tags, '$.version'), 0) < ?""",
        (TAGS_VERSION,),
    ).fetchall()
    updated = 0
    for row in rows:
        document = loads(row["brief_content"], None) or loads(row["document"], {}) or {}
        previous = loads(row["preference_tags"], None)
        tags = tag_decision(document.get("options") or [], row["option_label"], None,
                            emphasized=brief_focus(document))
        if isinstance(previous, dict):
            tags["reason"] = [tag for tag in previous.get("reason") or [] if isinstance(tag, str)]
        if args.dry_run:
            print(f"{row['id']}: {previous} -> {tags}")
        else:
            conn.execute("UPDATE decisions SET preference_tags = ? WHERE id = ?", (dumps(tags), row["id"]))
        updated += 1
    if not args.dry_run:
        conn.commit()
    conn.close()
    print(f"{'Would tag' if args.dry_run else 'Tagged'} {updated} decision(s).")


if __name__ == "__main__":
    main()
