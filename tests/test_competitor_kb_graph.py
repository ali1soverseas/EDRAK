"""Competitor knowledge-base profiles in the graph, and how the competitor worker's coverage reads them.

No Neo4j or model: the graph connection and the coverage model call are fakes. The profile ->
finding conversion and the coverage verdicts are code, and that is what these tests pin down.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace as NS

import pytest

from edrak.agents.competitor_intelligence import prior
from edrak.graph.entities import PUBLIC_WORKSPACE_ID
from edrak.graph.ingestion import kb_profiles

TODAY = "2026-11-08"
RECENT = "2026-11-01"
OLD = "2026-03-01"
SITE = "https://www.jumia.com.eg"


def src(value_key, value, quote, url=f"{SITE}/about", status="verified", as_of=RECENT):
    return {value_key: value, "quote": quote, "source_url": url, "as_of": as_of, "status": status}


PROFILE = {
    "name": "Jumia",
    "website": SITE,
    "official_domains": ["jumia.com.eg"],
    "description": src("value", "an online marketplace for Africa", "Jumia is an online marketplace for Africa."),
    "key_facts": {
        "headquarters": src("value", "Lagos, Nigeria", "Jumia is headquartered in Lagos, Nigeria."),
        "founded": src("value", "2012", "Jumia was founded in 2012.", as_of=OLD),
        "employees": None,
        "ceo": None,
    },
    "plans": [
        {"name": "Jumia Prime", "price": "EGP 99", "period": "per month", "includes": ["free delivery"],
         **src("unused", None, "Jumia Prime costs EGP 99 per month and includes free delivery.", url=f"{SITE}/prime")},
    ],
    "customer_segments": [
        src("value", "small sellers", "Jumia serves small sellers across Egypt.",
            url="https://news.example.net/jumia-sellers", status="third_party_only"),
    ],
    "claims": [{"claim": "the leading marketplace in Africa", **src("unused", None, "Jumia is the leading marketplace in Africa.")}],
    "aspects": {
        "products": {"label": "Products", "facts": [
            {"item": "catalog", "statement": "Jumia sells electronics, fashion and groceries online.", "relevance": "in_scope",
             **src("unused", None, "Jumia sells electronics, fashion and groceries online.", url=f"{SITE}/categories")},
            {"item": "catalog", "statement": "Jumia Pay processes mobile wallet payments.", "relevance": "outside_scope",
             **src("unused", None, "Jumia Pay processes mobile wallet payments.", url=f"{SITE}/pay")},
        ]},
    },
}


def facts():
    return kb_profiles.profile_facts("jumia.com.eg", "Jumia", PROFILE)


def by_field(rows):
    return {r["finding"]["kb_field"]: r for r in rows}


# ----------------------------------------------------------------------------- profile -> rows


def test_every_verified_field_becomes_a_public_kb_finding():
    rows = by_field(facts())
    assert set(rows) == {
        "description", "key_facts.headquarters", "key_facts.founded", "plans.0",
        "customer_segments.0", "claims.0", "aspects.products.0",
    }  # empty fields and the outside-scope aspect fact are skipped
    for r in rows.values():
        f, e = r["finding"], r["evidence"]
        assert f["workspace_id"] == PUBLIC_WORKSPACE_ID and f["origin"] == "kb_profile" and f["kb_key"] == "jumia.com.eg"
        assert "Jumia" in f["statement"] and f["request_id"] == "kb:jumia.com.eg"
        assert e["excerpt"] and e["retrieved_at"] == f["observed_at"] and e["workspace_ids"] == [PUBLIC_WORKSPACE_ID]


def test_claim_statuses_follow_the_source():
    rows = by_field(facts())
    assert rows["key_facts.headquarters"]["finding"]["verification_status"] == "official_claim"
    assert rows["customer_segments.0"]["finding"]["verification_status"] == "third_party_claim"
    assert rows["claims.0"]["finding"]["verification_status"] == "self_claim"
    assert rows["plans.0"]["finding"]["category"] == "pricing_packaging"
    assert rows["customer_segments.0"]["evidence"]["source_type"] == "web_page"


def test_ids_are_stable_across_rebuilds():
    assert [r["finding_id"] for r in facts()] == [r["finding_id"] for r in facts()]


class RecordingConn:
    def __init__(self, existing=None, domain_profile=None, name_only=()):
        self.existing, self.writes = existing, []
        self.domain_profile = domain_profile  # kb_key of a domain-keyed profile already on the company
        self.name_only = list(name_only)       # name-only kb_keys already on the company

    def read(self, q, **p):
        if "RETURN f.kb_key AS kb_key" in q:  # is there a domain-keyed profile for this company?
            return [{"kb_key": self.domain_profile}] if self.domain_profile else []
        assert p["slug"] == "jumia" and "jumia.com.eg" in p["domains"]
        return [{"id": self.existing, "by_domain": True}] if self.existing else []

    def read_write(self, q, **p):
        assert "STARTS WITH 'name:'" in q
        self.writes.append((q, p))
        return [{"keys": self.name_only}]

    def write(self, q, **p):
        self.writes.append((q, p))

    def write_batches(self, q, rows, **p):
        self.writes.append((q, dict(p, rows=rows)))


def test_sync_reuses_the_company_node_found_by_domain_and_prunes_old_facts():
    conn = RecordingConn(existing="jumia-egypt")
    result = kb_profiles.sync_kb_profile(conn, "jumia.com.eg", "Jumia", PROFILE)
    assert result == {"company_id": "jumia-egypt", "facts": 7, "superseded": []}
    upserts = [p for q, p in conn.writes if "MERGE (f:Finding" in q]
    assert upserts[0]["company_id"] == "jumia-egypt"
    prune = next(p for q, p in conn.writes if "DETACH DELETE f" in q)
    assert sorted(prune["keep"]) == sorted(r["finding_id"] for r in facts())


def test_a_domain_profile_removes_the_name_only_one_for_the_same_company():
    conn = RecordingConn(name_only=["name:jumia"])
    result = kb_profiles.sync_kb_profile(conn, "jumia.com.eg", "Jumia", PROFILE)
    assert result["superseded"] == ["name:jumia"]
    orphan = next(p for q, p in conn.writes if "e.kb_key IN $keys" in q)
    assert orphan["keys"] == ["name:jumia"]


def test_a_name_only_profile_is_not_written_over_a_domain_profile():
    conn = RecordingConn(domain_profile="jumia.com.eg")
    result = kb_profiles.sync_kb_profile(conn, "name:jumia", "Jumia", PROFILE)
    assert result["superseded_by"] == "jumia.com.eg" and result["facts"] == 0
    assert not any("MERGE (f:Finding" in q for q, _ in conn.writes)  # nothing new written
    cleanup = next(p for q, p in conn.writes if "DETACH DELETE f" in q)
    assert cleanup == {"kb_key": "name:jumia", "keep": []}           # its leftovers are removed

    class Ok(RecordingConn):
        def available(self): return True
    outcome = kb_profiles.try_sync_kb_profile("name:jumia", "Jumia", PROFILE, conn=Ok(domain_profile="jumia.com.eg"))
    assert outcome["status"] == "superseded"


def test_a_name_only_profile_is_written_when_no_domain_profile_exists():
    conn = RecordingConn()
    result = kb_profiles.sync_kb_profile(conn, "name:jumia", "Jumia", PROFILE)
    assert result["facts"] == 7 and result["superseded"] == []
    assert not any("STARTS WITH 'name:'" in q and "DETACH DELETE f" in q and "collect" in q for q, _ in conn.writes)


def test_sync_creates_a_slug_company_when_none_exists():
    assert kb_profiles.sync_kb_profile(RecordingConn(), "jumia.com.eg", "Jumia", PROFILE)["company_id"] == "jumia"


def test_try_sync_never_raises():
    class Broken:
        def available(self): return True
        def read(self, *a, **k): raise RuntimeError("neo4j down")
    outcome = kb_profiles.try_sync_kb_profile("k", "Jumia", PROFILE, conn=Broken())
    assert outcome["status"] == "failed" and "neo4j down" in outcome["reason"]


def test_try_sync_reports_indexed_and_skipped():
    class Off:
        def available(self): return False
    assert kb_profiles.try_sync_kb_profile("k", "Jumia", PROFILE, conn=Off())["status"] == "skipped"

    class Ok(RecordingConn):
        def available(self): return True
    outcome = kb_profiles.try_sync_kb_profile("jumia.com.eg", "Jumia", PROFILE, conn=Ok())
    assert outcome["status"] == "indexed" and outcome["facts"] == 7 and outcome["company_id"] == "jumia"


# ----------------------------------------------------------------------------- coverage


def as_graph_row(row):
    """A profile_facts row as findings_about returns it."""
    f, e = row["finding"], row["evidence"]
    return {"finding_id": row["finding_id"], "statement": f["statement"], "category": f["category"],
            "worker": f["worker"], "request_id": f["request_id"], "verification_status": f["verification_status"],
            "confidence": f["confidence"], "evidence_quality": None, "observed_at": f["observed_at"],
            "synthetic_only": False, "limitations": f["limitations"], "origin": f["origin"], "kb_key": f["kb_key"],
            "evidence": [dict(e, evidence_id=row["evidence_id"], observations=[])]}


class FakeConn:
    def __init__(self):
        self.domains = None

    def available(self): return True

    def read(self, q, **p):
        self.domains = p.get("domains")
        if p["ws"] == PUBLIC_WORKSPACE_ID and p["company_id"] == "jumia":
            return [as_graph_row(r) for r in facts()]
        return []


RULES = {
    "R1": ["headquartered"],
    "R2": ["prime"],
    "R3": ["small sellers"],
    "R4": ["founded"],
    "R5": ["leading marketplace"],
}


def responder(prompt):
    reqs = json.loads(prompt.split("REQUIREMENTS:")[1].split("EARLIER FINDINGS:")[0])
    cands = json.loads(prompt.split("EARLIER FINDINGS:")[1].split("RULES")[0])
    assert all(c.get("source") == "competitor knowledge base" for c in cands)
    matches = []
    for r in reqs:
        ids = [c["id"] for c in cands if any(k in c["finding"].lower() for k in RULES.get(r["id"], []))]
        if ids:
            matches.append(NS(requirement_id=r["id"], prior_ids=ids, answers="full"))
    return NS(matches=matches)


STATE = {
    "today": TODAY, "workspace_id": "sandbox", "parent_request_id": "req-now", "research_goal": "g",
    "competitors": ["Jumia"], "competitor_info": {"Jumia": {"website": SITE, "aliases": []}},
    "business_context": {"time_window_days": None},
    "research_requirements": [
        {"id": "R1", "competitor": "Jumia", "requirement": "Where Jumia is headquartered"},
        {"id": "R2", "competitor": "Jumia", "requirement": "Pricing of the Jumia Prime subscription"},
        {"id": "R3", "competitor": "Jumia", "requirement": "Which customer segments Jumia serves"},
        {"id": "R4", "competitor": "Jumia", "requirement": "When Jumia was founded"},
        {"id": "R5", "competitor": "Jumia", "requirement": "How Jumia positions itself in Africa"},
        {"id": "R6", "competitor": "Jumia", "requirement": "Jumia delivery times in Cairo"},
    ],
    "verified_findings": [], "search_results": [],
}


@pytest.fixture
def state(monkeypatch):
    import edrak.graph.connection as gc

    conn = FakeConn()
    monkeypatch.setattr(gc, "get_connection", lambda: conn)
    monkeypatch.setattr(prior, "_CompanyDocuments", lambda: NS(search=lambda *a, **k: []))
    monkeypatch.setattr(prior, "call_structured", lambda prompt, model: responder(prompt))
    monkeypatch.setattr(prior, "_official_required", lambda r: False)
    monkeypatch.setattr(prior, "save_node_output", lambda *a, **k: None)
    s = copy.deepcopy(STATE)
    s.update(prior.hybrid_retrieval_node(s))
    s.update(prior.assess_coverage_node(s))
    s["_conn"] = conn
    return s


def _cov(state):
    return {c["requirement_id"]: c for c in state["requirement_coverage"]}


def test_retrieval_matches_the_kb_company_by_domain(state):
    assert "jumia.com.eg" in state["_conn"].domains
    assert len(state["prior_findings"]["Jumia"]) == 7


def test_kb_coverage_verdicts(state):
    cov = _cov(state)
    assert cov["R1"]["status"] == "covered" and cov["R1"].get("from_knowledge_base")       # official, fresh, stable fact
    assert cov["R2"]["status"] == "insufficient" and "knowledge base" in cov["R2"]["reason"]  # official price: confirm terms
    assert cov["R3"]["status"] == "unverified" and "knowledge base" in cov["R3"]["reason"]    # third-party only
    assert cov["R4"]["status"] == "stale"                                                     # official, but fetched in March
    assert cov["R5"]["status"] == "unverified"                                                # marketing claim never covers
    assert cov["R6"]["status"] == "missing"


def test_reused_kb_findings_are_marked_and_keep_their_page(state):
    reused = {f["requirement_id"]: f for f in state["verified_findings"]}
    assert set(reused) == {"R1", "R2"}
    assert reused["R1"]["prior_source"] == "kb_profile" and reused["R1"]["kb_key"] == "jumia.com.eg"
    sources = {s["url"]: s for s in state["search_results"]}
    assert sources[f"{SITE}/about"]["source_class"] == "kb_official"


def test_only_uncovered_kb_requirements_are_searched(state):
    targets = {t["requirement_id"] for t in prior.coverage_targets(state)}
    assert targets == {"R2", "R3", "R4", "R5", "R6"}


# ----------------------------------------------------------------------------- build flow


@pytest.mark.parametrize("chunk_count", [12, 0])
def test_a_successful_build_is_indexed_into_the_graph_before_it_is_ready(monkeypatch, chunk_count):
    """build_for_entity: ... indexing -> graph_indexing -> ready, with the outcome stored on the profile."""
    import asyncio
    import contextlib

    from edrak.db import connection as db_connection
    from edrak.db.repositories import company as company_repo
    from edrak.db.repositories import competitor_kb as kb_repo
    from edrak.db.repositories import entities as entities_repo
    from edrak.knowledge import competitor_kb as kb

    events: list = []

    class DB:
        async def execute(self, *a, **k): pass
        async def commit(self): pass

    @contextlib.asynccontextmanager
    async def fake_db():
        yield DB()

    async def none(*a, **k): return None
    async def counts(*a, **k): return (5, chunk_count)
    async def no_pages(*a, **k): return []
    async def entity(*a, **k): return {"id": "e1", "name": "Jumia", "website_domain": "jumia.com.eg"}
    async def company(*a, **k): return {"name": "Pilot"}
    async def update_job(db, ws, eid, **f): events.append(("job", f.get("stage"), f.get("status")))
    async def set_graph_sync(db, key, outcome): events.append(("graph_sync", key, outcome["status"]))

    monkeypatch.setattr(db_connection, "get_db", fake_db)
    monkeypatch.setattr(entities_repo, "get_entity", entity)
    monkeypatch.setattr(entities_repo, "add_entity_link", none)
    monkeypatch.setattr(company_repo, "get_company", company)
    for name, fn in {"get_kb": none, "save_kb": none, "replace_chunks": none, "prune_pages": no_pages,
                     "count_chunks": counts, "list_pages": no_pages, "update_job": update_job,
                     "set_graph_sync": set_graph_sync}.items():
        monkeypatch.setattr(kb_repo, name, fn)
    monkeypatch.setattr(kb, "_context", lambda c: NS(market=None))
    monkeypatch.setattr(kb, "scope_key_for", lambda ctx: "s")
    monkeypatch.setattr(kb, "evidence_surfaces", lambda pages: ({}, []))
    monkeypatch.setattr(kb, "page_chunks", lambda *a: [])
    monkeypatch.setattr(kb, "write_vectors", lambda *a: None)
    monkeypatch.setattr(kb, "merge_verified_profile", lambda p, prev, pages: dict(p))
    monkeypatch.setattr(kb, "_pricing_status", lambda *a: "not_found")
    monkeypatch.setattr(kb, "terms_coverage", lambda p: {})
    monkeypatch.setattr(kb, "flag_conflicts", lambda p: [])

    pages = [NS(source_type="official", url=f"{SITE}/a"), NS(source_type="official", url=f"{SITE}/b")]
    result = NS(kb_key="jumia.com.eg", website=SITE, pages=pages, profile=copy.deepcopy(PROFILE), socials=[], removed_urls=set())
    builder = NS(build=lambda *a: result)

    synced = []
    monkeypatch.setattr(kb, "sync_profile_to_graph",
                        lambda k: synced.append(k["kb_key"]) or {"status": "indexed", "facts": 7, "at": "now"})
    monkeypatch.setattr(kb, "_semaphore", None)

    asyncio.run(kb.build_for_entity("ws", "e1", builder=builder))

    stages = [e[1] for e in events if e[0] == "job"]
    if chunk_count == 0:  # nothing could be read: the build failed, so nothing goes to the graph
        assert stages[-1] == "failed" and "graph_indexing" not in stages and synced == []
        return
    assert stages.index("graph_indexing") < stages.index("ready")
    assert synced == ["jumia.com.eg"]
    assert ("graph_sync", "jumia.com.eg", "indexed") in events
    assert events.index(("graph_sync", "jumia.com.eg", "indexed")) < [i for i, e in enumerate(events) if e[1] == "ready"][0]


def test_reuse_is_capped_per_requirement_and_still_covers(monkeypatch):
    """Five reusable earlier findings for one requirement: the best two are reused, it stays covered."""
    import edrak.graph.connection as gc

    statements = [f"Jumia sells electronics online in market {i}." for i in range(5)]
    rows = []
    for i, st in enumerate(statements):
        rows.append({
            "finding_id": f"run-f-{i}", "statement": st, "category": "product_feature",
            "worker": "competitor_intelligence", "request_id": "req-old", "verification_status": "verified",
            "confidence": 0.6 + i * 0.05, "evidence_quality": "medium", "observed_at": RECENT,
            "synthetic_only": False, "limitations": [], "origin": None, "kb_key": None,
            "evidence": [{"evidence_id": f"run-e-{i}", "source_type": "web_page", "source_url": f"{SITE}/sells/{i}",
                          "excerpt": st, "extracted_fact": st, "retrieved_at": RECENT, "is_synthetic": False,
                          "observations": []}],
        })

    class Conn(FakeConn):
        def read(self, q, **p):
            return rows if p["ws"] == "sandbox" else []

    def respond(prompt):
        cands = json.loads(prompt.split("EARLIER FINDINGS:")[1].split("RULES")[0])
        return NS(matches=[NS(requirement_id="R1", prior_ids=[c["id"] for c in cands], answers="full")])

    monkeypatch.setattr(gc, "get_connection", lambda: Conn())
    monkeypatch.setattr(prior, "_CompanyDocuments", lambda: NS(search=lambda *a, **k: []))
    monkeypatch.setattr(prior, "call_structured", lambda prompt, model: respond(prompt))
    monkeypatch.setattr(prior, "_official_required", lambda r: False)
    monkeypatch.setattr(prior, "save_node_output", lambda *a, **k: None)
    s = copy.deepcopy(STATE)
    s["research_requirements"] = [{"id": "R1", "competitor": "Jumia", "requirement": "What Jumia sells online"}]
    s.update(prior.hybrid_retrieval_node(s))
    s.update(prior.assess_coverage_node(s))

    cov = _cov(s)["R1"]
    assert cov["status"] == "covered"
    reused = [f["prior_finding_id"] for f in s["verified_findings"]]
    assert reused == ["run-f-4", "run-f-3"]  # the two most confident
