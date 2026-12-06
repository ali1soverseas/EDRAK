"""The workspace's own company profile as the starting point of its knowledge graph.

Before any analysis runs, the graph should already know whose workspace it is and what that company
sells, where, to whom and against whom. This module writes that from the company profile (onboarding,
the company screen, profile import), for any company:

    (Workspace)-[:OWNS_PROFILE]->(Company {id: slug(name), name, aliases, website, domains, summary})
    (Company)-[:OFFERS]->(Product)                 profile offerings
    (Company)-[:IN_INDUSTRY]->(Industry)           profile industries
    (Company)-[:OPERATES_IN {relation}]->(Market)  relation = serves | considers
    (Company)-[:COMPETES_WITH]->(Company)          tracked competitors (with their web domains)
    (Company)-[:SERVES]->(CustomerSegment)         target customer groups
    (Workspace)-[:TRACKS]->(Product|Industry|Market|Company)

* The company is keyed by ``slugify(name)``, the same id the run ingestion (writers.ingest_request) and the
  company fact sync use, so a run, an approved fact and the profile all land on one node. Its web domains
  are stored too, so the competitor knowledge base (kb_profiles.resolve_company_id), which matches by
  domain, finds the same node.
* Every link this module writes is merged on ``{source: 'company_profile'}`` and carries ``workspace_id``, so
  it never takes over a link a run or an approved fact wrote, and a later write removes only its own links
  whose target left the profile.
* A renamed company moves ``OWNS_PROFILE`` and the profile links to the new node; the old node keeps
  whatever runs wrote about it.
* Products, markets, industries and segments it created are deleted again once nothing links to them.
  A Company node is never deleted: it may belong to other analyses.

It knows nothing about SQLite: the caller passes a ``CompanyProfileRecord``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..connection import GraphConnection
from ..entities import COMPANY, INDUSTRY, MARKET, PRODUCT, SEGMENT, host_of, now_iso, slugify

SOURCE = "company_profile"

# (relationship, target label) per profile part. Labels and types are formatted into Cypher from this
# fixed table only, never from user input.
OFFERS = ("OFFERS", PRODUCT)
IN_INDUSTRY = ("IN_INDUSTRY", INDUSTRY)
OPERATES_IN = ("OPERATES_IN", MARKET)
COMPETES_WITH = ("COMPETES_WITH", COMPANY)
SERVES = ("SERVES", SEGMENT)
LINKS = (OFFERS, IN_INDUSTRY, OPERATES_IN, COMPETES_WITH, SERVES)
LINK_TYPES = sorted({rel for rel, _ in LINKS})
# Targets the workspace watches. Segments are left out: the run catalog does not read them back.
TRACKED_LABELS = (PRODUCT, INDUSTRY, MARKET, COMPANY)
# Nodes this module may delete once orphaned (never Company).
SWEPT_LABELS = (PRODUCT, INDUSTRY, MARKET, SEGMENT)

MAX_NAME_CHARS = 120  # a longer "name" is a sentence; it is skipped rather than made into a node


class ProfileMarket(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    relation: str = "serves"


class ProfileCompetitor(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    website: str | None = None


class CompanyProfileRecord(BaseModel):
    """The parts of a company profile the graph holds."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    aliases: list[str] = Field(default_factory=list)
    website: str | None = None
    description: str | None = None
    offerings: list[str] = Field(default_factory=list)
    industries: list[str] = Field(default_factory=list)
    markets: list[ProfileMarket] = Field(default_factory=list)
    competitors: list[ProfileCompetitor] = Field(default_factory=list)
    target_customers: list[str] = Field(default_factory=list)

    @property
    def company_id(self) -> str:
        return slugify(self.name)


@dataclass
class ProfilePublishResult:
    company_id: str = ""
    links: int = 0
    skipped: int = 0  # names that were empty, too long, or the company itself


def domains_of(*urls: str | None) -> list[str]:
    """Web hosts without 'www.', from full URLs or bare domains."""
    hosts = set()
    for url in urls:
        if url and url.strip():
            host = host_of(url if "://" in url else f"https://{url.strip()}")
            if host:
                hosts.add(host)
    return sorted(hosts)


def _dedupe(expr: str, addition: str) -> str:
    return f"reduce(acc = [], x IN coalesce({expr}, []) + {addition} | CASE WHEN x IN acc THEN acc ELSE acc + x END)"


# ----------------------------------------------------------------------------- rows


def link_rows(profile: CompanyProfileRecord) -> tuple[dict[tuple[str, str], list[dict[str, Any]]], int]:
    """Rows to write per (relationship, label), and how many names were skipped."""
    company_id = profile.company_id
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    seen: set[tuple[str, str]] = set()
    skipped = 0

    def add(link: tuple[str, str], name: str | None, **extra: Any) -> None:
        nonlocal skipped
        name = (name or "").strip()
        target_id = slugify(name)
        if not target_id or len(name) > MAX_NAME_CHARS or (link[1] == COMPANY and target_id == company_id):
            skipped += 1
            return
        if (link[0], target_id) in seen:
            return
        seen.add((link[0], target_id))
        groups.setdefault(link, []).append({"id": target_id, "name": name, **extra})

    for offering in profile.offerings:
        add(OFFERS, offering)
    for industry in profile.industries:
        add(IN_INDUSTRY, industry.replace("_", " ") if industry else industry)
    for market in profile.markets:
        relation = market.relation if market.relation in ("serves", "considers") else "serves"
        add(OPERATES_IN, market.name, relation=relation)
    for comp in profile.competitors:
        add(COMPETES_WITH, comp.name, website=comp.website, domains=domains_of(comp.website))
    for segment in profile.target_customers:
        add(SERVES, segment)
    return groups, skipped


# ----------------------------------------------------------------------------- queries

Q_COMPANY = f"""
MERGE (w:Workspace {{id: $ws}})
MERGE (c:Company {{id: $company_id}})
SET c.name = $name,
    c.website = coalesce($website, c.website),
    c.summary = coalesce($description, c.summary),
    c.aliases = {_dedupe("c.aliases", "$aliases")},
    c.domains = {_dedupe("c.domains", "$domains")}
WITH w, c
OPTIONAL MATCH (w)-[old:OWNS_PROFILE]->(prev:Company)
WHERE prev <> c
DELETE old
WITH DISTINCT w, c
MERGE (w)-[:OWNS_PROFILE]->(c)
"""

# Profile links of this workspace that are no longer in the profile: their target left it, or they hang off
# the company's old node after a rename.
Q_DROP_STALE_LINKS = """
MATCH (c:Company)-[r]->(t)
WHERE r.source = $source AND r.workspace_id = $ws AND type(r) IN $types
  AND NOT (c.id = $company_id AND type(r) + '|' + t.id IN $keep)
DELETE r
"""

Q_DROP_STALE_TRACKS = """
MATCH (:Workspace {id: $ws})-[r:TRACKS {source: $source}]->(t)
WHERE NOT labels(t)[0] + '|' + t.id IN $keep
DELETE r
"""

Q_SWEEP = """
MATCH (t)
WHERE t.source = $source AND any(l IN labels(t) WHERE l IN $labels) AND NOT (t)--()
DELETE t
"""


def _link_query(relationship: str, label: str) -> str:
    extra = ""
    if label == COMPANY:
        extra = f"""
SET t.website = coalesce(row.website, t.website),
    t.domains = {_dedupe("t.domains", "row.domains")}"""
    rel_props = "r.workspace_id = $ws, r.updated_at = $now"
    if relationship == OPERATES_IN[0]:
        rel_props += ", r.relation = row.relation"
    track = (
        "\nMERGE (w)-[k:TRACKS {source: $source}]->(t) ON CREATE SET k.since = $now" if label in TRACKED_LABELS else ""
    )
    # A Company target is shared with runs and the knowledge base, so it gets no `source` and is never swept.
    on_create = "t.name = row.name" if label == COMPANY else "t.name = row.name, t.source = $source"
    return f"""
UNWIND $rows AS row
MATCH (c:Company {{id: $company_id}}), (w:Workspace {{id: $ws}})
MERGE (t:{label} {{id: row.id}})
  ON CREATE SET {on_create}{extra}
MERGE (c)-[r:{relationship} {{source: $source}}]->(t)
SET {rel_props}{track}
"""


# ----------------------------------------------------------------------------- writer


def publish_profile(conn: GraphConnection, workspace_id: str, profile: CompanyProfileRecord) -> ProfilePublishResult:
    """Write the company and its profile links. Safe to repeat; removes only its own links that went stale."""
    company_id = profile.company_id
    if not company_id:
        raise ValueError("the company name must contain at least one letter or digit")
    result = ProfilePublishResult(company_id=company_id)

    conn.write(
        Q_COMPANY,
        ws=workspace_id,
        company_id=company_id,
        name=profile.name.strip(),
        website=(profile.website or "").strip() or None,
        description=(profile.description or "").strip() or None,
        aliases=[a.strip() for a in profile.aliases if a and a.strip()],
        domains=domains_of(profile.website),
    )

    groups, result.skipped = link_rows(profile)
    keep = [f"{rel}|{row['id']}" for (rel, _), rows in groups.items() for row in rows]
    keep_tracks = [f"{label}|{row['id']}" for (_, label), rows in groups.items() if label in TRACKED_LABELS for row in rows]
    conn.write(Q_DROP_STALE_LINKS, ws=workspace_id, company_id=company_id, source=SOURCE, types=LINK_TYPES, keep=keep)
    conn.write(Q_DROP_STALE_TRACKS, ws=workspace_id, source=SOURCE, keep=keep_tracks)

    now = now_iso()
    for (relationship, label), rows in groups.items():
        conn.write_batches(
            _link_query(relationship, label), rows, ws=workspace_id, company_id=company_id, source=SOURCE, now=now
        )
        result.links += len(rows)

    conn.write(Q_SWEEP, source=SOURCE, labels=list(SWEPT_LABELS))
    return result
