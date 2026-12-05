"""Copy verified competitor profiles (knowledge/competitor_kb.py) into the graph.

SQLite (``competitor_kb.profile``) stays the source of truth; Neo4j holds a projection that can be
rebuilt from it at any time (``scripts/sync_competitor_kb_to_graph.py``). After the sync, the
competitor worker's normal prior-knowledge step (agents/competitor_intelligence/prior.py) sees
profile facts exactly like findings from earlier runs, so it searches the web only for what the
profile does not already answer.

What is written, per profile field that the knowledge base verified against a page:

    (:Finding {origin: 'kb_profile', kb_key, workspace_id: PUBLIC_WORKSPACE_ID,
               verification_status: official_claim | third_party_claim | self_claim, observed_at})
        -[:SUPPORTED_BY]->(:Evidence {origin: 'kb_profile', source_url, excerpt: <the verified quote>,
                                      extracted_fact: <the verified value>, retrieved_at: <page fetched_at>})
    (:Finding)-[:ABOUT]->(:Company)

* Public scope: profiles are shared across workspaces (public facts about Jumia are the same for
  everyone), so their findings live under ``PUBLIC_WORKSPACE_ID``. Run findings stay per workspace;
  ``findings_about`` reads both.
* Company identity: the graph keys companies by ``slugify(name)``. The sync reuses an existing
  Company node whose id is that slug or whose ``domains`` contain the profile's website domain, so
  "AMD" from a run and "Advanced Micro Devices" from the knowledge base land on one node.
* Statuses: a fact quoted from the company's own site is an ``official_claim``, not a verified fact;
  a fact only third-party pages give is a ``third_party_claim``; marketing claims about itself are
  ``self_claim`` and never cover a requirement on their own (see prior.py).
* Rebuilds replace: findings of a kb_key that the new profile no longer has are deleted.
* Name-only profiles are superseded: a build that could not find the official site is stored as
  ``name:<name>``. When a later build finds the site, its profile (keyed by domain) deletes the
  name-only facts about the same Company, and a name-only profile is never written over a company
  that already has a domain-keyed profile, so the rebuild script cannot bring them back.

Never raises into the caller: the graph is optional.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterable, Optional

from ..entities import PUBLIC_WORKSPACE_ID, host_of, primitive_props, slugify, stable_id

logger = logging.getLogger(__name__)

KB_ORIGIN = "kb_profile"
KB_WORKER = "competitor_kb"

OFFICIAL_CONFIDENCE = 0.75
THIRD_PARTY_CONFIDENCE = 0.5
SELF_CLAIM_CONFIDENCE = 0.4

_ASPECT_CATEGORY = (
    (re.compile(r"pric|plan|licen|fee|cost|monetiz", re.I), "pricing_packaging"),
    (re.compile(r"product|offer|feature|technolog|service|capabilit", re.I), "product_feature"),
    (re.compile(r"customer|segment|audience|buyer", re.I), "target_customer"),
    (re.compile(r"market|expansion|news|partner|launch|growth", re.I), "market_signal"),
    (re.compile(r"position|brand|strategy", re.I), "positioning"),
)


def _category_for(text: str) -> str:
    for pattern, category in _ASPECT_CATEGORY:
        if pattern.search(text or ""):
            return category
    return "other"


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split()).strip(" .")


def _status_of(field: dict[str, Any], *, self_claim: bool = False) -> tuple[str, float]:
    if self_claim:
        return "self_claim", SELF_CLAIM_CONFIDENCE
    if field.get("status") == "verified":
        return "official_claim", OFFICIAL_CONFIDENCE
    return "third_party_claim", THIRD_PARTY_CONFIDENCE


def _with_name(name: str, statement: str) -> str:
    """Statements must name the competitor, or prior.py's mention check drops them."""
    statement = _clean(statement)
    return statement if name.lower() in statement.lower() else f"{name}: {statement}"


def _fact(kb_key: str, name: str, path: str, statement: str, value: str, field: dict[str, Any],
          category: str, *, self_claim: bool = False) -> Optional[dict[str, Any]]:
    url, quote = field.get("source_url") or field.get("doc_url"), _clean(field.get("quote"))
    if not url or not quote or not _clean(statement):
        return None
    status, confidence = _status_of(field, self_claim=self_claim)
    as_of = field.get("as_of")
    statement = _with_name(name, statement) + "."
    host = host_of(url)
    evidence_id = stable_id("kb", kb_key, url, quote)
    return {
        "finding_id": stable_id("kb", kb_key, path, re.sub(r"\W+", " ", statement.lower())),
        "evidence_id": evidence_id,
        "finding": primitive_props({
            "statement": statement,
            "category": category,
            "confidence": confidence,
            "worker": KB_WORKER,
            "origin": KB_ORIGIN,
            "kb_key": kb_key,
            "kb_field": path,
            "workspace_id": PUBLIC_WORKSPACE_ID,
            "request_id": f"kb:{kb_key}",
            "verification_status": status,
            "observed_at": as_of,
            "limitations": [
                "From the competitor knowledge base: quoted from the cited page, not independently verified."
            ],
        }),
        "evidence": primitive_props({
            "source_type": "official_documentation" if status != "third_party_claim" else "web_page",
            "source_url": url,
            "source_title": host,
            "publisher": host,
            # The knowledge base checked both against the page: the quote is on it, the value uses its words.
            "excerpt": quote,
            "extracted_fact": _clean(value),
            "retrieved_at": as_of,
            "is_synthetic": False,
            "origin": KB_ORIGIN,
            "kb_key": kb_key,
            "workspace_ids": [PUBLIC_WORKSPACE_ID],
        }),
    }


def profile_facts(kb_key: str, name: str, profile: dict[str, Any]) -> list[dict[str, Any]]:
    """Verified profile fields -> finding/evidence rows. Pure: no Neo4j."""
    rows: list[Optional[dict[str, Any]]] = []
    p = profile or {}

    def sourced(path: str, field: Any, template: str, category: str) -> None:
        if isinstance(field, dict) and field.get("value"):
            value = _clean(field["value"])
            rows.append(_fact(kb_key, name, path, template.format(name=name, value=value), value, field, category))

    sourced("description", p.get("description"), "{name} describes what it does as: {value}", "positioning")
    facts = p.get("key_facts") or {}
    sourced("key_facts.founded", facts.get("founded"), "{name} was founded in {value}", "other")
    sourced("key_facts.headquarters", facts.get("headquarters"), "{name} is headquartered in {value}", "other")
    sourced("key_facts.employees", facts.get("employees"), "{name} has {value} employees", "other")
    sourced("key_facts.ceo", facts.get("ceo"), "{name}'s chief executive is {value}", "other")
    sourced("ownership", p.get("ownership"), "{name} ownership: {value}", "other")
    sourced("parent_company", p.get("parent_company"), "{name}'s parent company is {value}", "other")
    sourced("pricing_model", p.get("pricing_model"), "{name} pricing model: {value}", "pricing_packaging")

    for i, o in enumerate(p.get("offerings") or []):
        if not isinstance(o, dict) or not o.get("official_name"):
            continue
        parts = [f"{name} offers {_clean(o['official_name'])}"]
        if o.get("category"):
            parts[0] += f" ({_clean(o['category'])})"
        if o.get("summary"):
            parts.append(_clean(o["summary"]))
        if o.get("price"):
            parts.append(f"priced at {_clean(o['price'])}")
        if o.get("features"):
            parts.append("features: " + ", ".join(_clean(f) for f in o["features"]))
        value = "; ".join(parts[1:]) or _clean(o["official_name"])
        category = "pricing_packaging" if o.get("price") else "product_feature"
        rows.append(_fact(kb_key, name, f"offerings.{i}", "; ".join(parts), f"{o['official_name']} {value}", o, category))

    for i, pl in enumerate(p.get("plans") or []):
        if not isinstance(pl, dict) or not pl.get("name"):
            continue
        terms = " ".join(_clean(x) for x in (pl.get("price"), pl.get("period")) if x)
        statement = f"{name} plan {_clean(pl['name'])}" + (f": {terms}" if terms else "")
        if pl.get("includes"):
            statement += "; includes " + ", ".join(_clean(x) for x in pl["includes"])
        rows.append(_fact(kb_key, name, f"plans.{i}", statement, f"{pl['name']} {terms}", pl, "pricing_packaging"))

    for i, po in enumerate(p.get("policies") or []):
        if isinstance(po, dict) and po.get("summary"):
            topic = _clean(po.get("topic") or "policy")
            rows.append(_fact(kb_key, name, f"policies.{i}", f"{name} {topic} terms: {po['summary']}",
                              po["summary"], po, "pricing_packaging" if topic in ("payment", "delivery") else "other"))

    for key, template, category in (
        ("customer_segments", "{name} serves {value}", "target_customer"),
        ("markets_served", "{name} serves the market {value}", "market_signal"),
        ("channels", "{name} sells through {value}", "positioning"),
        ("partners", "{name} names {value} as a partner or customer", "market_signal"),
    ):
        for i, field in enumerate(p.get(key) or []):
            sourced(f"{key}.{i}", field, template, category)

    for i, c in enumerate(p.get("claims") or []):
        if isinstance(c, dict) and c.get("claim"):
            rows.append(_fact(kb_key, name, f"claims.{i}", f"{name} says about itself: {c['claim']}",
                              c["claim"], c, "positioning", self_claim=True))

    for i, n in enumerate(p.get("recent_news") or []):
        if isinstance(n, dict) and n.get("headline"):
            when = f" ({_clean(n['date'])})" if n.get("date") else ""
            text = f"{_clean(n['headline'])}. {_clean(n.get('summary'))}"
            rows.append(_fact(kb_key, name, f"recent_news.{i}", f"{name} news{when}: {text}", text, n, "market_signal"))

    for aspect_id, aspect in (p.get("aspects") or {}).items():
        if not isinstance(aspect, dict):
            continue
        for i, f in enumerate(aspect.get("facts") or []):
            # Facts outside the target company's field are kept in the profile but answer nothing.
            if not isinstance(f, dict) or not f.get("statement") or f.get("relevance") == "outside_scope":
                continue
            category = _category_for(f"{aspect_id} {aspect.get('label', '')} {f.get('item', '')}")
            rows.append(_fact(kb_key, name, f"aspects.{aspect_id}.{i}", f["statement"], f["statement"], f, category))

    seen: set[str] = set()
    out = []
    for row in rows:
        if row and row["finding_id"] not in seen:
            seen.add(row["finding_id"])
            out.append(row)
    return out


def _domains(website: Optional[str], extra: Iterable[str] = ()) -> list[str]:
    hosts = set()
    for value in [website, *extra]:
        if value:
            host = host_of(value if "://" in value else f"https://{value}")
            if host:
                hosts.add(host)
    return sorted(hosts)


Q_RESOLVE_COMPANY = """
MATCH (c:Company)
WHERE c.id = $slug OR any(d IN coalesce(c.domains, []) WHERE d IN $domains)
RETURN c.id AS id, any(d IN coalesce(c.domains, []) WHERE d IN $domains) AS by_domain
ORDER BY by_domain DESC, c.id = $slug DESC
LIMIT 1
"""

Q_UPSERT_COMPANY = """
MERGE (c:Company {id: $id})
ON CREATE SET c.name = $name
SET c.kb_key = $kb_key,
    c.domains = [d IN coalesce(c.domains, []) WHERE NOT d IN $domains] + $domains,
    c.aliases = CASE WHEN $name IN coalesce(c.aliases, []) OR c.name = $name
                     THEN coalesce(c.aliases, []) ELSE coalesce(c.aliases, []) + $name END
"""

Q_UPSERT_FACTS = """
MATCH (c:Company {id: $company_id})
UNWIND $rows AS row
MERGE (e:Evidence {evidence_id: row.evidence_id})
SET e += row.evidence
MERGE (f:Finding {finding_id: row.finding_id})
SET f += row.finding
MERGE (f)-[:SUPPORTED_BY]->(e)
MERGE (f)-[:ABOUT]->(c)
"""

Q_DELETE_STALE = """
MATCH (f:Finding {origin: 'kb_profile', kb_key: $kb_key})
WHERE NOT f.finding_id IN $keep
DETACH DELETE f
"""

Q_DELETE_ORPHAN_EVIDENCE = """
MATCH (e:Evidence {origin: 'kb_profile', kb_key: $kb_key})
WHERE NOT (e)<-[:SUPPORTED_BY]-(:Finding)
DETACH DELETE e
"""


NAME_ONLY_PREFIX = "name:"  # knowledge/competitor_kb.kb_key_for: no website found

# The same company may sit on a node named by slug (name-only build) or found by domain: match both,
# and by name or alias.
_SAME_COMPANY = "(c.id IN [$company_id, $slug] OR c.name = $name OR $name IN coalesce(c.aliases, []))"

Q_DOMAIN_PROFILE_FOR_COMPANY = f"""
MATCH (f:Finding {{origin: 'kb_profile'}})-[:ABOUT]->(c:Company)
WHERE {_SAME_COMPANY} AND NOT f.kb_key STARTS WITH 'name:' AND f.kb_key <> $kb_key
RETURN f.kb_key AS kb_key
LIMIT 1
"""

Q_DELETE_NAME_ONLY = f"""
MATCH (f:Finding {{origin: 'kb_profile'}})-[:ABOUT]->(c:Company)
WHERE {_SAME_COMPANY} AND f.kb_key STARTS WITH 'name:' AND f.kb_key <> $kb_key
WITH collect(DISTINCT f.kb_key) AS keys, collect(DISTINCT f) AS findings
FOREACH (f IN findings | DETACH DELETE f)
RETURN keys
"""

Q_DELETE_ORPHAN_EVIDENCE_OF = """
MATCH (e:Evidence {origin: 'kb_profile'})
WHERE e.kb_key IN $keys AND NOT (e)<-[:SUPPORTED_BY]-(:Finding)
DETACH DELETE e
"""


def is_name_only(kb_key: str) -> bool:
    return (kb_key or "").startswith(NAME_ONLY_PREFIX)


def resolve_company_id(conn: Any, name: str, domains: list[str]) -> str:
    rows = conn.read(Q_RESOLVE_COMPANY, slug=slugify(name), domains=domains)
    return rows[0]["id"] if rows else slugify(name)


def sync_kb_profile(conn: Any, kb_key: str, name: str, profile: dict[str, Any],
                    website: Optional[str] = None) -> dict[str, Any]:
    """Write one profile's facts to the graph and delete the ones it no longer has.

    Returns {"company_id", "facts", "superseded": [name-only kb_keys it replaced]}, or
    {"company_id", "facts": 0, "superseded_by": kb_key} when this name-only profile is not written
    because the company already has a domain-keyed one. Raises on Neo4j errors;
    ``try_sync_kb_profile`` does not.
    """
    domains = _domains(website or (profile or {}).get("website"), (profile or {}).get("official_domains") or [])
    company_id = resolve_company_id(conn, name, domains)
    if is_name_only(kb_key):
        newer = conn.read(Q_DOMAIN_PROFILE_FOR_COMPANY, company_id=company_id, slug=slugify(name), name=name, kb_key=kb_key)
        if newer:
            # A domain-keyed profile exists: drop whatever this name-only one left behind, write nothing.
            conn.write(Q_DELETE_STALE, kb_key=kb_key, keep=[])
            conn.write(Q_DELETE_ORPHAN_EVIDENCE, kb_key=kb_key)
            return {"company_id": company_id, "facts": 0, "superseded_by": newer[0]["kb_key"]}
    conn.write(Q_UPSERT_COMPANY, id=company_id, name=name, kb_key=kb_key, domains=domains)
    rows = profile_facts(kb_key, name, profile)
    if rows:
        conn.write_batches(Q_UPSERT_FACTS, rows, company_id=company_id)
    conn.write(Q_DELETE_STALE, kb_key=kb_key, keep=[r["finding_id"] for r in rows])
    conn.write(Q_DELETE_ORPHAN_EVIDENCE, kb_key=kb_key)
    superseded: list[str] = []
    if not is_name_only(kb_key):
        found = conn.read_write(Q_DELETE_NAME_ONLY, company_id=company_id, slug=slugify(name), name=name, kb_key=kb_key)
        superseded = list(found[0]["keys"]) if found else []
        if superseded:
            conn.write(Q_DELETE_ORPHAN_EVIDENCE_OF, keys=superseded)
            logger.info("Removed name-only knowledge-base facts %s for company %s (replaced by %s)",
                        superseded, company_id, kb_key)
    return {"company_id": company_id, "facts": len(rows), "superseded": superseded}


def try_sync_kb_profile(kb_key: str, name: str, profile: dict[str, Any],
                        website: Optional[str] = None, conn: Any = None) -> dict[str, Any]:
    """``sync_kb_profile`` on the shared connection. Never raises; always says what happened:

    {"status": "indexed", "facts", "company_id", "superseded", "at"}   written to Neo4j
    {"status": "superseded", "superseded_by", "company_id", "at"}      name-only profile not written
    {"status": "skipped", "reason", "at"}                 graph disabled or unreachable
    {"status": "failed",  "reason", "at"}                 Neo4j error (the build still succeeds)
    """
    from ..entities import now_iso

    try:
        from ..connection import get_connection

        conn = conn or get_connection()
        if not conn.available():
            return {"status": "skipped", "reason": "graph disabled or unreachable", "at": now_iso()}
        result = sync_kb_profile(conn, kb_key, name, profile, website)
        if result.get("superseded_by"):
            return {"status": "superseded", **result, "at": now_iso()}
        logger.info("Indexed %d knowledge-base facts for %s into the graph (company %s)",
                    result["facts"], name, result["company_id"])
        return {"status": "indexed", **result, "at": now_iso()}
    except Exception as exc:  # noqa: BLE001 - the graph never blocks a knowledge-base build
        logger.warning("Could not index knowledge-base profile %s into the graph", kb_key, exc_info=True)
        return {"status": "failed", "reason": f"{type(exc).__name__}: {exc}"[:300], "at": now_iso()}
