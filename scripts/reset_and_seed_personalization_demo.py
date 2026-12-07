"""Wipe the app data and seed a decision history for trying personalization by hand.

What it does, in order:
1. Backs up data/edrak.db and data/orchestration_checkpoints.db to data/backups/<time>/.
2. Takes the newest brief that has options as a template (kept in memory).
3. Deletes all app data. Kept for every account: users, workspaces, sessions and
   settings. Kept for the demo account only: its company setup (profile, links,
   markets and the entities they point to, data sources, connectors).
4. Seeds decided market-entry briefs into the demo account's workspace, each with
   three options and a typed reason, tagged by the real tagger.

Restore: stop the backend, then copy the two files from the backup folder over data/.

    python scripts/reset_and_seed_personalization_demo.py --email haitham@company.com
"""

from __future__ import annotations

import argparse
import copy
import json
import shutil
import sqlite3
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend" / "src"))

from edrak.DecisionAnalysis.personalization import (  # noqa: E402
    HISTORY_POOL,
    embed_texts,
    infer_preference,
    past_text,
    request_text,
    select_relevant,
    tag_decision,
)

DB = ROOT / "data" / "edrak.db"
CHECKPOINTS = ROOT / "data" / "orchestration_checkpoints.db"

# Kept for every account.
KEEP_ALL = {
    "users", "workspaces", "sessions", "user_preferences", "workspace_settings",
    "notification_preferences", "external_source_policies", "external_source_allowlist",
    "sqlite_sequence",
}
# Kept for the demo workspace only.
KEEP_DEMO = {"company_profiles", "company_links", "company_markets", "company_data_sources", "connectors"}

USE_CASE = "market_entry_expansion"

# Each past decision: the brief question, three options, which one was chosen, the typed
# reason, and how many days ago it was recorded. Option wording stresses different
# criteria so the tagger has something to compare.
HISTORY: list[dict[str, Any]] = [
    {
        "question": "Should we enter Saudi Arabia through a local cloud partner or directly?",
        "markets": ["Saudi Arabia"],
        "chosen": "A",
        "title": "Enter Saudi Arabia with a local cloud partner",
        "reason": "We need to be live before the deadline and keep the budget low.",
        "days_ago": 12,
        "options": [
            ("Partner with a local cloud provider", "Reach customers quickly through a partner's existing data centres.",
             ["Sign a reseller alliance with a local cloud provider", "Launch GPU capacity this quarter"],
             ["Reach the market sooner", "Lower upfront spend"]),
            ("Build our own regional data centre", "Own the infrastructure and keep full control of the customer relationship.",
             ["Staff an in-house operations team", "Build a facility in Riyadh"],
             ["Long-term ownership of the platform"]),
            ("Wait for the next platform generation", "Hold off until the evidence on demand is stronger.",
             ["Monitor sovereign AI tenders", "Revisit in two quarters"],
             ["Avoid committing before demand is proven"]),
        ],
    },
    {
        "question": "How should we enter the UAE sovereign AI data-centre market?",
        "markets": ["United Arab Emirates"],
        "chosen": "A",
        "title": "Join the UAE sovereign AI programme through an alliance",
        "reason": "The partnership gets us there sooner and with lower risk.",
        "days_ago": 25,
        "options": [
            ("Join a sovereign AI alliance", "Enter through a joint go-to-market with a national champion.",
             ["Sign a partnership with the national AI programme", "Co-sell through the alliance channel"],
             ["Faster access to government buyers", "Shared go-to-market"]),
            ("Sell directly to government buyers", "Build a direct sales team and keep control of pricing.",
             ["Hire an in-house public-sector team", "Bid on tenders directly"],
             ["Higher margin per deal"]),
            ("Pilot with one ministry first", "Run a reversible pilot before any wider commitment.",
             ["Offer a three-month pilot", "Decide after the pilot"],
             ["Learn before committing"]),
        ],
    },
    {
        "question": "What is the best way to enter Qatar's enterprise AI market?",
        "markets": ["Qatar"],
        "chosen": "C",
        "title": "Start Qatar with a low-cost pilot",
        "reason": "It is the cheapest path and the pilot is reversible.",
        "days_ago": 40,
        "options": [
            ("Open a Doha sales office", "Build local presence to win enterprise accounts.",
             ["Hire a local sales team", "Sponsor regional events"],
             ["Stronger customer relationships"]),
            ("Partner with a systems integrator", "Use an integrator's channel to reach enterprises.",
             ["Sign an integrator alliance", "Train their engineers"],
             ["Wider reach through the partner ecosystem"]),
            ("Run a pilot with two enterprises", "Test demand with a small pilot that can be undone.",
             ["Offer a paid pilot to two enterprises", "Exit if adoption is weak"],
             ["Low cost to learn", "Easy exit if demand is weak"]),
        ],
    },
    {
        "question": "Should we enter Egypt now or after the regional rollout?",
        "markets": ["Egypt"],
        "chosen": "A",
        "title": "Enter Egypt now with a telecom alliance",
        "reason": "Speed matters most here, and the alliance reduces the risk.",
        "days_ago": 55,
        "options": [
            ("Enter now with a telecom alliance", "Move fast through a telecom operator's network.",
             ["Sign an alliance with a telecom operator", "Launch within two months"],
             ["First to market", "Faster customer adoption"]),
            ("Enter after the Gulf rollout", "Wait until the Gulf launch is stable.",
             ["Sequence Egypt after the UAE and Saudi launches"],
             ["Learn from the Gulf launch"]),
            ("License the platform to a local firm", "Let a local company run it under licence.",
             ["Sign a licensing deal", "Keep a small oversight team"],
             ["Revenue without operating cost"]),
        ],
    },
    {
        "question": "How should we expand into Kuwait's data-centre market?",
        "markets": ["Kuwait"],
        "chosen": "B",
        "title": "Kuwait: build a compliant in-country deployment",
        "reason": "Data residency and regulation decide this one; it has to be compliant.",
        "days_ago": 260,
        "options": [
            ("Serve Kuwait from the UAE region", "Use existing UAE capacity to serve Kuwaiti customers.",
             ["Route Kuwaiti workloads to the UAE region"],
             ["No new infrastructure"]),
            ("Build an in-country deployment", "Keep data in Kuwait to meet data residency rules.",
             ["Deploy capacity inside Kuwait", "Pass the national privacy audit"],
             ["Meets regulation and data residency"]),
            ("Wait for regional regulation to settle", "Hold until the rules are clear.",
             ["Track the draft data law"],
             ["Avoid rework if the rules change"]),
        ],
    },
]

# A new request the seeded history should match. Printed as a suggestion for the manual test.
SUGGESTED_GOAL = "Should NVIDIA enter Saudi Arabia and the UAE with AI data-centre capacity, and how?"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}Z"


def _id() -> str:
    return uuid.uuid4().hex


def backup() -> Path:
    folder = ROOT / "data" / "backups" / _now().strftime("%Y-%m-%d_%H-%M-%S")
    folder.mkdir(parents=True, exist_ok=True)
    for path in (DB, CHECKPOINTS):
        if not path.exists():
            continue
        src = sqlite3.connect(path)
        dst = sqlite3.connect(folder / path.name)
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
    return folder


def _row(conn: sqlite3.Connection, sql: str, params: tuple) -> dict[str, Any] | None:
    row = conn.execute(sql, params).fetchone()
    return dict(row) if row else None


def load_template(conn: sqlite3.Connection) -> dict[str, Any]:
    brief = _row(conn, """SELECT * FROM briefs WHERE document LIKE '%"options"%' AND use_case = ?
                          ORDER BY created_at DESC LIMIT 1""", (USE_CASE,))
    if not brief:
        raise SystemExit(f"No {USE_CASE} brief with options to use as a template.")
    request_id = brief["request_id"]
    return {
        "brief": brief,
        "request": _row(conn, "SELECT * FROM business_requests WHERE request_id = ?", (request_id,)),
        "plan": _row(conn, "SELECT * FROM research_plans WHERE request_id = ? ORDER BY created_at DESC LIMIT 1", (request_id,)),
        "run": _row(conn, "SELECT * FROM runs WHERE request_id = ?", (request_id,)),
    }


def wipe(conn: sqlite3.Connection, workspace_id: str) -> None:
    conn.execute("PRAGMA foreign_keys = OFF")
    # Some triggers make rows immutable (evidence snapshots, audit). Drop them for the
    # wipe and put the same definitions back afterwards.
    triggers = [(name, sql) for name, sql in conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND sql IS NOT NULL")]
    for name, _ in triggers:
        conn.execute(f'DROP TRIGGER "{name}"')
    try:
        _delete_rows(conn, workspace_id)
    finally:
        for _, sql in triggers:
            conn.execute(sql)
        conn.commit()
        conn.execute("PRAGMA foreign_keys = ON")


def _delete_rows(conn: sqlite3.Connection, workspace_id: str) -> None:
    tables = [name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    for table in tables:
        if table in KEEP_ALL or table.startswith("brief_search_"):
            continue  # brief_search_* are the full-text index's own tables
        if table == "brief_search":
            conn.execute("DELETE FROM brief_search")
        elif table in KEEP_DEMO:
            conn.execute(f'DELETE FROM "{table}" WHERE workspace_id IS NOT ?', (workspace_id,))
        elif table == "entities":
            conn.execute("""DELETE FROM entities WHERE id NOT IN
                            (SELECT entity_id FROM company_markets WHERE workspace_id = ? AND entity_id IS NOT NULL)""",
                         (workspace_id,))
        else:
            conn.execute(f'DELETE FROM "{table}"')


def wipe_checkpoints() -> None:
    if not CHECKPOINTS.exists():
        return
    conn = sqlite3.connect(CHECKPOINTS)
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        conn.execute(f'DELETE FROM "{name}"')
    conn.commit()
    conn.execute("VACUUM")
    conn.close()


def _insert(conn: sqlite3.Connection, table: str, row: dict[str, Any]) -> None:
    columns = list(row)
    conn.execute(
        f'INSERT INTO "{table}" ({", ".join(columns)}) VALUES ({", ".join("?" for _ in columns)})',
        [row[column] for column in columns],
    )


def _option(key: str, title: str, thesis: str, steps: list[str], opportunities: list[str],
            template: dict[str, Any]) -> dict[str, Any]:
    option = copy.deepcopy(template)
    option.update({
        "option_id": f"opt-{key.lower()}", "key": key, "title": title, "description": thesis, "thesis": thesis,
        "what_we_would_do": steps,
        "opportunities": [{"text": text, "how_to_capture": "", "signal_ids": [], "metric_refs": []} for text in opportunities],
        "trade_offs": [], "risks": [], "supporting_signal_ids": [], "metric_refs": [], "metric_uids": [],
        "evidence_refs": [],
    })
    return option


def _unlinked(competitors: list[Any]) -> list[Any]:
    """Competitors without their entity ids: the entities are deleted with the rest of the data."""
    return [{**item, "entity_id": None} if isinstance(item, dict) else item for item in competitors]


def _replace_options(node: Any, options: list[dict[str, Any]]) -> Any:
    """Swap every options list in the brief document (top level, deck, decision analysis)."""
    if isinstance(node, dict):
        out = {}
        for key, value in node.items():
            if key == "options" and isinstance(value, list) and value and isinstance(value[0], dict) and "key" in value[0]:
                out[key] = copy.deepcopy(options)
            else:
                out[key] = _replace_options(value, options)
        return out
    if isinstance(node, list):
        return [_replace_options(item, options) for item in node]
    return node


def seed(conn: sqlite3.Connection, template: dict[str, Any], user_id: str, workspace_id: str,
         history: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    history = HISTORY if history is None else history
    base_doc = json.loads(template["brief"]["document"])
    option_template = base_doc["options"][0]
    seeded = []
    for number, item in enumerate(history, start=1):
        recorded = _now() - timedelta(days=item["days_ago"])
        stamp = _iso(recorded)
        request_id, plan_id, brief_id, decision_id = _id(), _id(), _id(), _id()
        options = [
            _option(key, *spec, template=option_template)
            for key, spec in zip("ABC", item["options"])
        ]

        request = dict(template["request"])
        request.update({
            "request_id": request_id, "workspace_id": workspace_id, "created_by": user_id, "launched_by": "user",
            "title": item["question"], "goal": item["question"], "markets": json.dumps(item["markets"]),
            "status": "completed", "monitor_id": None, "parent_request_id": None,
            "created_at": stamp, "updated_at": stamp, "completed_at": stamp,
            "competitors": json.dumps(_unlinked(json.loads(request.get("competitors") or "[]"))),
        })
        _insert(conn, "business_requests", request)

        if template["plan"]:
            plan = dict(template["plan"])
            plan.update({"plan_id": plan_id, "request_id": request_id, "created_at": stamp})
            for column in ("approved_by", "rejected_by"):
                if plan.get(column):
                    plan[column] = user_id
            _insert(conn, "research_plans", plan)

        run = dict(template["run"])
        run.update({"request_id": request_id, "plan_id": plan_id if template["plan"] else None, "status": "completed",
                    "triggered_by": user_id, "error": None, "started_at": stamp, "completed_at": stamp,
                    "created_at": stamp, "updated_at": stamp})
        _insert(conn, "runs", run)

        doc = _replace_options(copy.deepcopy(base_doc), options)
        doc.update({"brief_id": brief_id, "brief_no": number, "analysis_id": request_id, "analysis_title": item["question"],
                    "title": item["question"], "question": item["question"], "created_at": stamp,
                    "personalization": None})
        doc_request = doc.get("request") or {}
        doc_request.update({"request_id": request_id, "goal": item["question"], "created_at": stamp})
        doc_context = doc_request.setdefault("business_context", {})
        doc_context["markets"] = item["markets"]
        doc_context["competitors"] = _unlinked(doc_context.get("competitors") or [])
        doc["request"] = doc_request

        brief = dict(template["brief"])
        brief.update({"id": brief_id, "workspace_id": workspace_id, "request_id": request_id, "number": number,
                      "title": item["question"], "requested_by": user_id, "lifecycle": "decided",
                      "document": json.dumps(doc, ensure_ascii=False), "generated_at": stamp,
                      "created_at": stamp, "updated_at": stamp})
        _insert(conn, "briefs", brief)

        tags = tag_decision(options, item["chosen"], item["reason"])
        _insert(conn, "decisions", {
            "id": decision_id, "workspace_id": workspace_id, "brief_id": brief_id, "option_label": item["chosen"],
            "title": item["title"], "rationale": item["reason"], "owner_id": user_id, "review_on": None,
            "status": "decided", "recorded_by": user_id, "recorded_at": stamp, "action_plan_id": None,
            "preference_tags": json.dumps(tags),
        })
        _insert(conn, "evidence_snapshots", {
            "id": _id(), "decision_id": decision_id, "brief_id": brief_id, "source_count": 0,
            "worker_count": brief.get("worker_count") or 0, "brief_content": json.dumps(doc, ensure_ascii=False),
        })
        seeded.append({"title": item["title"], "chosen": item["chosen"], "tags": tags, "days_ago": item["days_ago"],
                       "request": doc["request"]})

    conn.execute("DELETE FROM workspace_counters WHERE workspace_id = ?", (workspace_id,))
    conn.execute("INSERT INTO workspace_counters (workspace_id, key, value) VALUES (?, 'brief', ?)",
                 (workspace_id, len(history)))
    conn.commit()
    return seeded


def preview(conn: sqlite3.Connection, workspace_id: str, request: dict[str, Any]) -> dict[str, Any]:
    """What a new run with SUGGESTED_GOAL would receive, using the app's own settings."""
    from edrak.core.config import settings

    conn.row_factory = sqlite3.Row
    rows = [dict(row) for row in conn.execute("""
        SELECT d.id, d.title, d.option_label, d.preference_tags, d.recorded_at,
               json_extract(b.document, '$.question') AS question,
               json_extract(b.document, '$.request.business_context.markets') AS markets,
               json_extract(b.document, '$.request.business_context.targets') AS targets,
               json_extract(b.document, '$.request.business_context.offering') AS offering,
               json_extract(b.document, '$.request.business_context.competitors') AS competitors
        FROM decisions d JOIN briefs b ON b.id = d.brief_id
        WHERE d.workspace_id = ? AND b.use_case = ? AND d.status = 'decided' AND d.preference_tags IS NOT NULL
        ORDER BY d.recorded_at DESC LIMIT ?""", (workspace_id, USE_CASE, HISTORY_POOL))]
    vectors = embed_texts([request_text(request), *[past_text(row) for row in rows]])
    from edrak.DecisionAnalysis.personalization import _cosine

    similarity = {row["title"]: round(_cosine(vectors[0], vector), 3) for row, vector in zip(rows, vectors[1:])}
    chosen = select_relevant(rows, request, k=settings.PERSONALIZATION_HISTORY_K,
                             threshold=settings.PERSONALIZATION_SIMILARITY_MIN,
                             min_matches=settings.PERSONALIZATION_MIN_MATCHES, embed=embed_texts)
    preference = infer_preference(chosen, aspect_bar=settings.PERSONALIZATION_ASPECT_BAR,
                                  focus_k=settings.PERSONALIZATION_FOCUS_K,
                                  half_life_days=settings.PERSONALIZATION_HALF_LIFE_DAYS)
    return {"similarity": similarity, "preference": preference}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--email", required=True, help="The account that gets the decision history.")
    parser.add_argument("--yes", action="store_true", help="Skip the confirmation prompt.")
    args = parser.parse_args(argv)

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    user = _row(conn, "SELECT id FROM users WHERE email = ?", (args.email,))
    if not user:
        print(f"No account with email {args.email}.", file=sys.stderr)
        return 2
    workspace = _row(conn, "SELECT id FROM workspaces WHERE owner_id = ? ORDER BY created_at LIMIT 1", (user["id"],))
    if not workspace:
        print("That account has no workspace.", file=sys.stderr)
        return 2
    if not args.yes and input("This deletes all app data except accounts and settings. Type 'wipe' to go on: ") != "wipe":
        return 1

    template = load_template(conn)
    folder = backup()
    print(f"Backed up to {folder}")
    wipe(conn, workspace["id"])
    wipe_checkpoints()
    print("App data deleted.")

    seeded = seed(conn, template, user["id"], workspace["id"])
    for item in seeded:
        print(f"  {item['days_ago']:>3} days ago  chose {item['chosen']}  {item['title']}  ->  {item['tags']}")

    request = copy.deepcopy(seeded[0]["request"])
    request["goal"] = SUGGESTED_GOAL
    request.setdefault("business_context", {})["markets"] = ["Saudi Arabia", "United Arab Emirates"]
    result = preview(conn, workspace["id"], request)
    print("\nSimilarity to the suggested question:")
    for title, score in result["similarity"].items():
        print(f"  {score:.3f}  {title}")
    print(f"\nA new run would get: {json.dumps(result['preference'], indent=2)}")
    try:
        conn.execute("VACUUM")  # reclaim space; skipped if the running backend holds the file
    except sqlite3.OperationalError:
        pass
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
