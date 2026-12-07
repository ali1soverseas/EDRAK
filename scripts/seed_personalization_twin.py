"""Give a second account the same setup as the personalization demo account, with different choices.

What it does, in order:
1. Backs up data/edrak.db and data/orchestration_checkpoints.db to data/backups/<time>/.
2. Copies the source account's business context into the target's workspace: company profile,
   links, markets, the entities they point to (with their links), data sources (without
   secrets) and connectors. The target's own business context is replaced.
3. Restores the uploaded documents of both accounts from the backup made before the wipe
   (the wipe removed their rows; the files stayed in data/uploads). They are restored as
   "uploaded"; the backend indexes them again when it next starts.
4. Seeds the same decided market-entry briefs into the target's workspace, but with the
   choices and reasons in TWIN_CHOICES, so the two accounts have different preferences.

    python scripts/seed_personalization_twin.py --source haitham@company.com --target fred@company.com \
        --documents-from data/backups/2026-12-06_18-59-15/edrak.db
"""

from __future__ import annotations

import argparse
import copy
import json
import sqlite3
import sys
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import reset_and_seed_personalization_demo as demo  # noqa: E402

# Per question in demo.HISTORY: (chosen option, decision title, typed reason). The source account
# leans to speed, cost, partnerships and low risk; these lean to in-house control, revenue,
# quality and scale.
TWIN_CHOICES = [
    ("B", "Build our own data centre in Saudi Arabia",
     "We want our own team in control of the platform for the long term."),
    ("B", "Sell directly to UAE government buyers",
     "Direct sales keep control of the customer relationship and the margin."),
    ("A", "Open a Doha sales office",
     "A local team gives enterprise customers a premium customer experience."),
    ("B", "Enter Egypt after the Gulf rollout",
     "Scale first: enter once the Gulf platform has the capacity to serve Egypt well."),
    ("A", "Serve Kuwait from the UAE region",
     "Serving Kuwait from the UAE region adds volume to capacity we already run."),
]
SUGGESTED_GOAL = demo.SUGGESTED_GOAL

CONTEXT_TABLES = ("company_markets", "company_links", "company_data_sources", "connectors")
DOCUMENT_RESET = {"status": "uploaded", "index_progress": 0, "error_message": None, "indexed_at": None}
# Filled again by indexing; left out of the insert so the column defaults apply.
DOCUMENT_REDO = ("guardrail_status", "guardrail_notes", "retrievability")


def _id() -> str:
    return uuid.uuid4().hex


def _rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(sql, params)]


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}


def _account(conn: sqlite3.Connection, email: str) -> tuple[str, str]:
    user = demo._row(conn, "SELECT id FROM users WHERE lower(email) = lower(?)", (email,))
    if not user:
        raise SystemExit(f"No account with email {email}.")
    workspace = demo._row(conn, "SELECT id FROM workspaces WHERE owner_id = ? ORDER BY created_at LIMIT 1", (user["id"],))
    if not workspace:
        raise SystemExit(f"{email} has no workspace.")
    return user["id"], workspace["id"]


def copy_context(conn: sqlite3.Connection, source: str, target: str) -> dict[str, int]:
    """Replace the target workspace's business context with a copy of the source's."""
    counts: dict[str, int] = {}
    conn.execute("PRAGMA foreign_keys = OFF")
    target_entities = [r["id"] for r in _rows(conn, "SELECT id FROM entities WHERE workspace_id = ?", (target,))]
    for entity_id in target_entities:
        conn.execute("DELETE FROM entity_links WHERE entity_id = ?", (entity_id,))
    for table in (*CONTEXT_TABLES, "entities", "company_profiles"):
        conn.execute(f'DELETE FROM "{table}" WHERE workspace_id = ?', (target,))

    profile = demo._row(conn, "SELECT * FROM company_profiles WHERE workspace_id = ?", (source,))
    if not profile:
        raise SystemExit("The source account has no company profile.")
    demo._insert(conn, "company_profiles", {**profile, "workspace_id": target})
    counts["company_profiles"] = 1

    entity_ids: dict[str, str] = {}
    for entity in _rows(conn, "SELECT * FROM entities WHERE workspace_id = ?", (source,)):
        entity_ids[entity["id"]] = _id()
        demo._insert(conn, "entities", {**entity, "id": entity_ids[entity["id"]], "workspace_id": target})
        for link in _rows(conn, "SELECT * FROM entity_links WHERE entity_id = ?", (entity["id"],)):
            demo._insert(conn, "entity_links", {**link, "id": _id(), "entity_id": entity_ids[entity["id"]]})
    counts["entities"] = len(entity_ids)

    for table in CONTEXT_TABLES:
        rows = _rows(conn, f'SELECT * FROM "{table}" WHERE workspace_id = ?', (source,))
        columns = _columns(conn, table)
        for row in rows:
            row = {**row, "workspace_id": target}
            if "id" in columns:
                row["id"] = _id()
            if "entity_id" in columns and row.get("entity_id"):
                row["entity_id"] = entity_ids.get(row["entity_id"], row["entity_id"])
            for secret in ("secret", "secret_ref"):
                if secret in columns:
                    row[secret] = None  # secrets are encrypted per workspace; they are entered again
            demo._insert(conn, table, row)
        counts[table] = len(rows)
    conn.commit()
    conn.execute("PRAGMA foreign_keys = ON")
    return counts


def restore_documents(conn: sqlite3.Connection, backup_db: Path, workspaces: list[str]) -> list[str]:
    """Bring back the document rows of `workspaces` from `backup_db`, ready to be indexed again."""
    old = sqlite3.connect(f"file:{backup_db}?mode=ro", uri=True)
    old.row_factory = sqlite3.Row
    columns = _columns(conn, "documents")
    restored = []
    for workspace_id in workspaces:
        for row in _rows(old, "SELECT * FROM documents WHERE workspace_id = ?", (workspace_id,)):
            if demo._row(conn, "SELECT id FROM documents WHERE id = ?", (row["id"],)):
                continue
            if not (demo.ROOT / "data" / row["storage_uri"]).exists():
                print(f"  skipped {row['name']}: its file is missing", file=sys.stderr)
                continue
            row = {k: v for k, v in row.items() if k in columns and k not in DOCUMENT_REDO}
            row.update({k: v for k, v in DOCUMENT_RESET.items() if k in columns})
            row["connector_id"] = None
            demo._insert(conn, "documents", row)
            restored.append(f"{workspace_id[:8]}  {row['name']}")
    old.close()
    conn.commit()
    return restored


def twin_history() -> list[dict[str, Any]]:
    history = copy.deepcopy(demo.HISTORY)
    for item, (chosen, title, reason) in zip(history, TWIN_CHOICES, strict=True):
        if chosen == item["chosen"]:
            raise SystemExit(f"'{item['question']}' would get the same choice in both accounts.")
        item.update({"chosen": chosen, "title": title, "reason": reason})
    return history


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", required=True, help="The account whose setup and briefs are copied.")
    parser.add_argument("--target", required=True, help="The account that gets them, with different choices.")
    parser.add_argument("--documents-from", type=Path, help="A backup database holding the uploaded documents to restore.")
    args = parser.parse_args(argv)

    conn = sqlite3.connect(demo.DB)
    conn.row_factory = sqlite3.Row
    _, source_ws = _account(conn, args.source)
    target_user, target_ws = _account(conn, args.target)
    if demo._row(conn, "SELECT 1 AS x FROM business_requests WHERE workspace_id = ?", (target_ws,)):
        raise SystemExit(f"{args.target} already has analyses; this script only seeds an empty workspace.")
    history = twin_history()
    template = demo.load_template(conn)

    folder = demo.backup()
    print(f"Backed up to {folder}")

    print(f"Business context copied: {copy_context(conn, source_ws, target_ws)}")
    if args.documents_from:
        restored = restore_documents(conn, args.documents_from, [source_ws, target_ws])
        print(f"Documents restored ({len(restored)}), waiting to be indexed:")
        for line in restored:
            print(f"  {line}")

    seeded = demo.seed(conn, template, target_user, target_ws, history=history)
    for item in seeded:
        print(f"  {item['days_ago']:>3} days ago  chose {item['chosen']}  {item['title']}  ->  {item['tags']}")

    request = copy.deepcopy(seeded[0]["request"])
    request["goal"] = SUGGESTED_GOAL
    request.setdefault("business_context", {})["markets"] = ["Saudi Arabia", "United Arab Emirates"]
    for label, workspace_id in (("source", source_ws), ("target", target_ws)):
        result = demo.preview(conn, workspace_id, request)
        print(f"\nA new run in the {label} account would get: {json.dumps(result['preference'].get('focus') or result['preference'])}")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
