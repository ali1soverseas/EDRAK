"""The company profile as the start of a workspace's knowledge graph, for any company.

The writer is checked with a recording connection; the sync with a real temporary database and a fake graph.
"""

import pytest
from graph_sync_fixtures import FakeGraph
from test_company_research_graph_sync import add, company, run, sync, sync_on  # noqa: F401 - sync_on is a fixture

from edrak.company_research import graph_sync
from edrak.db.repositories import company as company_repo
from edrak.graph.ingestion import company_profile as cp
from edrak.graph.ingestion.company_profile import CompanyProfileRecord, link_rows, publish_profile

WS = "workspace-a"


class Recorder:
    def __init__(self):
        self.calls = []

    def write(self, query, **params):
        self.calls.append((query, params))

    def write_batches(self, query, rows, **params):
        self.calls.append((query, {**params, "rows": list(rows)}))


def profile(**overrides):
    data = {
        "name": "Nile Foods",
        "aliases": ["Nile Foods Co."],
        "website": "https://www.nilefoods.example",
        "description": "Packaged foods for North Africa.",
        "offerings": ["Frozen vegetables", "Juices"],
        "industries": ["food_and_beverage"],
        "markets": [{"name": "Egypt", "relation": "serves"}, {"name": "Morocco", "relation": "considers"}],
        "competitors": [{"name": "Delta Foods", "website": "deltafoods.example"}],
        "target_customers": ["Supermarkets"],
    }
    data.update(overrides)
    return CompanyProfileRecord(**data)


def links_by_type(rec):
    out = {}
    for query, params in rec.calls:
        for rel, label in cp.LINKS:
            if f"MERGE (t:{label} " in query and f"[r:{rel} " in query:
                out[rel] = params["rows"]
    return out


# ---------------------------------------------------------------------------- writer


def test_the_company_is_keyed_like_runs_and_facts_and_owned_by_the_workspace():
    rec = Recorder()
    result = publish_profile(rec, WS, profile())
    query, params = rec.calls[0]
    assert result.company_id == params["company_id"] == "nile-foods"  # slugify(name), as ingest_request does
    assert "MERGE (w)-[:OWNS_PROFILE]->(c)" in query
    assert params["domains"] == ["nilefoods.example"]  # lets the knowledge base find this node by domain
    assert params["aliases"] == ["Nile Foods Co."] and params["ws"] == WS


def test_a_rename_moves_ownership_to_the_new_company_node():
    query = Recorder()
    publish_profile(query, WS, profile(name="Nile Foods Group"))
    q = query.calls[0][0]
    assert "OPTIONAL MATCH (w)-[old:OWNS_PROFILE]->(prev:Company)" in q and "DELETE old" in q
    assert q.index("DELETE old") < q.index("MERGE (w)-[:OWNS_PROFILE]->(c)")


def test_every_part_of_the_profile_becomes_a_link():
    rec = Recorder()
    result = publish_profile(rec, WS, profile())
    links = links_by_type(rec)
    assert [r["name"] for r in links["OFFERS"]] == ["Frozen vegetables", "Juices"]
    assert [r["name"] for r in links["IN_INDUSTRY"]] == ["food and beverage"]
    assert [(r["name"], r["relation"]) for r in links["OPERATES_IN"]] == [("Egypt", "serves"), ("Morocco", "considers")]
    assert [(r["name"], r["domains"]) for r in links["COMPETES_WITH"]] == [("Delta Foods", ["deltafoods.example"])]
    assert [r["name"] for r in links["SERVES"]] == ["Supermarkets"]
    assert result.links == 7 and result.skipped == 0


def test_the_company_itself_duplicates_and_sentences_are_skipped():
    groups, skipped = link_rows(profile(
        offerings=["Juices", "juices", "x" * 200],
        competitors=[{"name": "Nile Foods"}, {"name": "Delta Foods"}],
        markets=[{"name": "Egypt", "relation": "nonsense"}],
    ))
    assert [r["name"] for r in groups[cp.OFFERS]] == ["Juices"]
    assert [r["name"] for r in groups[cp.COMPETES_WITH]] == ["Delta Foods"]
    assert groups[cp.OPERATES_IN][0]["relation"] == "serves"  # an unknown relation falls back to serves
    assert skipped == 2  # the 200-character "offering" and the company listed as its own competitor


def test_profile_links_never_take_over_links_runs_or_facts_wrote():
    rec = Recorder()
    publish_profile(rec, WS, profile())
    link_queries = [q for q, _ in rec.calls if "UNWIND $rows" in q]
    assert link_queries
    for query in link_queries:
        assert "{source: $source}]->(t)" in query  # merged on its own tag, not on any edge of that type


def test_a_later_save_drops_only_its_own_stale_links():
    rec = Recorder()
    publish_profile(rec, WS, profile(offerings=["Juices"]))
    drop_links = next(p for q, p in rec.calls if "type(r) IN $types" in q)
    drop_tracks = next(p for q, p in rec.calls if "[r:TRACKS {source: $source}]" in q)
    assert drop_links["source"] == "company_profile" and drop_links["types"] == cp.LINK_TYPES
    assert "OFFERS|juices" in drop_links["keep"] and "OFFERS|frozen-vegetables" not in drop_links["keep"]
    assert "Product|juices" in drop_tracks["keep"] and "CustomerSegment|supermarkets" not in drop_tracks["keep"]


def test_competitors_are_shared_and_never_swept_segments_are_not_tracked():
    rec = Recorder()
    publish_profile(rec, WS, profile())
    by_label = {label: q for q, _ in rec.calls for _, label in cp.LINKS if f"MERGE (t:{label} " in q}
    assert "t.source = $source" not in by_label["Company"].split("ON CREATE SET")[1].split("\n")[0]
    assert "t.domains" in by_label["Company"]
    assert "TRACKS" not in by_label["CustomerSegment"]
    sweep = rec.calls[-1][1]
    assert "Company" not in sweep["labels"] and sweep["source"] == "company_profile"


def test_a_profile_without_a_usable_name_is_refused():
    with pytest.raises(ValueError):
        publish_profile(Recorder(), WS, profile(name="!!!"))


# ---------------------------------------------------------------------------- the profile as the sync sees it


def test_the_repository_profile_maps_to_the_graph_record(sync_on):
    async def go(db):
        ws = await company(db, "Nile Foods")
        await company_repo.save_company(db, ws, {
            "offerings": ["Juices"],
            "industries": ["retail", "other"],
            "industry_other": "Cold chain",
            "markets": [{"name": "Egypt", "relation": "serves"}],
            "competitors": [{"name": "Delta Foods", "website": "https://deltafoods.example"}],
            "target_customer_groups": ["Supermarkets"],
            "website": "https://nilefoods.example",
        })
        return graph_sync.profile_record(await company_repo.get_company(db, ws))

    record = run(go)
    assert record.name == "Nile Foods" and record.website == "https://nilefoods.example"
    assert record.offerings == ["Juices"] and record.industries == ["retail", "Cold chain"]
    assert [(m.name, m.relation) for m in record.markets] == [("Egypt", "serves")]
    assert [c.name for c in record.competitors] == ["Delta Foods"]
    assert "deltafoods.example" in (record.competitors[0].website or "")
    assert record.target_customers == ["Supermarkets"]


def test_no_name_means_no_record():
    assert graph_sync.profile_record({"name": "  "}) is None


# ---------------------------------------------------------------------------- sync


def test_the_first_sync_sets_up_the_company_before_its_facts(sync_on):
    graph = FakeGraph()

    async def seed(db):
        ws = await company(db)
        await add(db, ws)
        return ws

    ws = run(seed)
    result = sync(ws, graph)
    queries = [q for q, _ in graph.calls]
    owns = next(i for i, q in enumerate(queries) if "OWNS_PROFILE" in q)
    facts = next(i for i, q in enumerate(queries) if "MERGE (f:CompanyFact" in q)
    assert owns < facts
    assert result.profile_published and result.published == 1


def test_a_profile_without_facts_still_sets_up_the_graph(sync_on):
    graph = FakeGraph()

    async def seed(db):
        ws = await company(db)
        await company_repo.save_company(db, ws, {"offerings": ["Widgets"]})
        return ws

    result = sync(run(seed), graph)
    assert result.profile_published and result.published == 0
    offers = [p["rows"] for q, p in graph.calls if "[r:OFFERS " in q]
    assert offers and offers[0][0]["name"] == "Widgets"


def test_a_profile_change_alone_rewrites_the_profile_not_the_facts(sync_on):
    graph = FakeGraph()

    async def seed(db):
        ws = await company(db)
        await add(db, ws)
        return ws

    ws = run(seed)
    sync(ws, graph)
    graph.calls.clear()

    run(lambda db: company_repo.save_company(db, ws, {"offerings": ["Gadgets"]}))
    result = sync(ws, graph)
    assert result.profile_published and result.published == 0 and graph.published() == []

    graph.calls.clear()
    again = sync(ws, graph)
    assert not again.profile_published and graph.calls == []  # unchanged: the graph is not contacted


def test_a_failing_profile_write_does_not_block_the_facts_and_is_retried(sync_on):
    async def seed(db):
        ws = await company(db)
        await add(db, ws)
        return ws

    ws = run(seed)
    result = sync(ws, FakeGraph(fail_on="OWNS_PROFILE"))
    assert not result.profile_published and result.published == 1 and result.error

    healthy = FakeGraph()
    retry = sync(ws, healthy)
    assert retry.profile_published and retry.published == 0  # only the profile was still pending
