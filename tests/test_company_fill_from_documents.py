"""Uploaded files fill what the website left empty, straight into the profile and the knowledge graph.

The model is replaced by fakes that answer from the text they are sent; the graph by a recording fake.
"""

import json
import re

import pytest
from graph_sync_fixtures import FakeGraph
from test_company_research_graph_sync import add, change, company, rows, run, sync_on  # noqa: F401 - sync_on is a fixture

from edrak.company_profile.models import ProfileFields
from edrak.company_research import from_documents as fd
from edrak.company_research.models import CompanyFact, Confidence, FactStatus, NewFact, SourceTier
from edrak.core.config import settings
from edrak.db.repositories import company as company_repo
from edrak.db.repositories import company_facts as facts_repo
from edrak.db.repositories import documents as documents_repo
from edrak.db.repositories import research_runs as runs_repo
from edrak.company_research.models import ResearchRunStatus
from edrak.graph.ingestion.company_facts import CompanyFactRecord, document_of

BLOCK = re.compile(r'<untrusted_source id="(S\d+)">\n(.*?)\n</untrusted_source>', re.DOTALL)

REPORT = [
    "Our headquarters is in Cairo, Egypt.",
    "Amal Nasr is the chief executive officer of Nile Foods.",
    "Nile Foods was founded in 1998 in Alexandria.",
]


def fact_llm(wanted):
    """Answers with each (category, key, phrase) whose phrase is in a source it was sent, quoting it."""
    def call(messages):
        text = messages[1]["content"]
        facts = []
        for source, body in BLOCK.findall(text):
            for category, key, value, phrase in wanted:
                if phrase in body:
                    facts.append({"category": category, "key": key, "value": value, "source": source,
                                  "quote": phrase, "confidence": "high"})
        return json.dumps({"facts": facts})
    return call


FACTS = [
    ("locations", "headquarters", "Cairo, Egypt", "Our headquarters is in Cairo, Egypt."),
    ("leadership", "ceo", "Amal Nasr", "Amal Nasr is the chief executive officer of Nile Foods."),
    ("history", "founded_year", "1998", "Nile Foods was founded in 1998 in Alexandria."),
]


def profile_llm(calls=None):
    def call(messages):
        if calls is not None:
            calls.append(messages)
        return json.dumps({
            "profile": {"notes": "Nile Foods makes packaged foods.", "products": ["Frozen vegetables"],
                        "industry": "retail", "markets": ["Egypt"], "target_customers": ["Supermarkets"]},
            "field_sources": {k: ["S1"] for k in ("notes", "products", "industry", "markets", "target_customers")},
        })
    return call


async def upload(db, ws, name="Annual report 2025.pdf", chunks=REPORT, status="indexed", guardrail="clean", content_hash="h1"):
    doc = await documents_repo.create_document(
        db, workspace_id=ws, name=name, storage_uri=f"uploads/{name}", mime_type="application/pdf", size_bytes=10,
        content_hash=content_hash, uploaded_by=None, status=status,
    )
    await documents_repo.replace_chunks(
        db, workspace_id=ws, document_id=doc["id"], embedding_model=None,
        chunks=[{"id": f"{doc['id']}-{i}", "content": c, "flags": [], "excluded": False} for i, c in enumerate(chunks)],
    )
    await documents_repo.update_document(db, doc["id"], guardrail_status=guardrail)
    return doc["id"]


def fill(ws, graph, facts=FACTS, profile_calls=None):
    return run(lambda db: fd._fill(db, ws, fact_llm(facts), profile_llm(profile_calls), None, graph))


@pytest.fixture
def fill_on(sync_on, monkeypatch):
    monkeypatch.setattr(settings, "COMPANY_DOCUMENT_FILL", True)
    monkeypatch.setattr(settings, "COMPANY_RESEARCH_IMPORTANT_CATEGORIES", "leadership,locations,history")


# ---------------------------------------------------------------------------- what is missing


def stored(category, key, status=FactStatus.APPROVED):
    return CompanyFact(
        id=f"{category}-{key}", workspace_id="w", category=category, key=key, value="x", value_type="text",
        source_tier=SourceTier.OWN_SITE, source_url="https://a.example", quote="x", observed_at="t",
        confidence=Confidence.HIGH, status=status, created_at="t", updated_at="t",
    )


def new(category, key, group=None):
    return NewFact(
        workspace_id="w", category=category, key=key, value="v", source_tier=SourceTier.UPLOADED_DOCUMENT,
        source_url=fd.document_url("d1", "a b.pdf"), quote="v", confidence=Confidence.HIGH, conflict_group=group,
    )


def test_gaps_are_empty_profile_parts_and_important_categories_without_a_fact():
    company = {"description": "", "offerings": ["Juices"], "industries": [], "industry_other": "Cold chain",
               "markets": [], "target_customer_groups": []}
    assert fd.profile_gaps(company) == ["description", "markets", "target_customer_groups"]
    facts = [stored("leadership", "ceo"), stored("history", "founded_year", FactStatus.REJECTED)]
    assert fd.category_gaps(facts, ("leadership", "history", "financials")) == ["history", "financials"]


def test_files_only_fill_keys_no_fact_holds_and_their_facts_are_approved():
    kept = fd.keep_new_facts(
        [new("leadership", "ceo"), new("locations", "headquarters"), new("history", "founded_year", "g1"),
         new("history", "founded_year", "g1")],
        [stored("leadership", "ceo"), stored("locations", "headquarters", FactStatus.REJECTED)],
    )
    assert [(f.category, f.key) for f in kept] == [("locations", "headquarters"), ("history", "founded_year")]
    assert all(f.status == FactStatus.APPROVED and f.conflict_group is None for f in kept)


def test_the_importer_reading_fills_only_the_empty_profile_fields():
    found = ProfileFields(notes="Makes food.", products=["Juices"], industry="other", markets=["Egypt"])
    assert fd.profile_fields(found, ["description", "industries", "markets"]) == {
        "description": "Makes food.", "markets": [{"name": "Egypt", "relation": "serves"}],
    }  # "other" is not an industry, and offerings were not empty


def test_a_file_address_has_no_spaces_and_unquotes_to_the_knowledge_base_document():
    url = fd.document_url("d1", "Annual report 2025.pdf")
    assert url == "internal://d1/Annual%20report%202025.pdf"
    assert fd.document_node_id(url) == "internal://d1/Annual report 2025.pdf"  # the knowledge base's source_uri
    assert fd.document_id_of(url) == "d1" and fd.document_id_of("https://a.example") is None
    record = CompanyFactRecord(fact_id="f", category="locations", key="headquarters", value="Cairo", quote="q",
                               source_url=url, source_tier="uploaded_document", confidence="high")
    assert document_of(record) == {"document_id": "internal://d1/Annual report 2025.pdf", "document_title": "Annual report 2025.pdf"}


# ---------------------------------------------------------------------------- the fill


def test_a_thin_website_is_filled_from_the_uploaded_file_into_the_profile_and_graph(fill_on):
    graph = FakeGraph()

    async def seed(db):
        ws = await company(db, "Nile Foods")
        await add(db, ws, key="ceo", value="Amal Nasr")  # the website already found the chief executive
        await upload(db, ws)
        return ws

    ws = run(seed)
    result = fill(ws, graph)
    assert result.category_gaps == ["locations", "history"]
    assert result.facts_added == 2 and result.synced

    facts = run(lambda db: facts_repo.list_facts(db, ws, source_tier=SourceTier.UPLOADED_DOCUMENT))
    assert sorted(f.key for f in facts) == ["founded_year", "headquarters"]  # the website's ceo is not duplicated
    assert all(f.status == FactStatus.APPROVED and f.source_url.startswith("internal://") for f in facts)

    profile = run(lambda db: company_repo.get_company(db, ws))
    assert profile["offerings"] == ["Frozen vegetables"] and profile["industries"] == ["retail"]
    assert [m["name"] for m in profile["markets"]] == ["Egypt"]

    # Straight into the graph: the profile, and the file's facts linked to the file's Document node.
    assert any("OWNS_PROFILE" in q for q, _ in graph.calls)
    fact_rows = [r for q, p in graph.calls if "MERGE (f:CompanyFact" in q for r in p["rows"]]
    from_file = [r for r in fact_rows if r["props"]["source_tier"] == "uploaded_document"]
    assert len(from_file) == 2
    assert {r["document_id"] for r in from_file} == {"internal://" + fd.document_id_of(from_file[0]["props"]["source_url"]) + "/Annual report 2025.pdf"}
    assert "MERGE (f)-[:FROM_DOCUMENT]->(d)" in next(q for q, _ in graph.calls if "MERGE (f:CompanyFact" in q)


def test_a_company_without_a_website_still_gets_a_graph_from_its_files(fill_on):
    async def seed(db):
        ws = await company(db, "Nile Foods")
        await upload(db, ws)
        return ws

    result = fill(run(seed), FakeGraph())
    assert result.facts_added == 3 and set(result.profile_filled) == set(fd.PROFILE_FIELDS)


def test_nothing_is_read_when_nothing_is_missing(fill_on):
    calls = []

    async def seed(db):
        ws = await company(db, "Nile Foods")
        for key, category in (("ceo", "leadership"), ("headquarters", "locations"), ("founded_year", "history")):
            await add(db, ws, key=key, category=category, value="x")
        await company_repo.save_company(db, ws, {
            "description": "d", "offerings": ["o"], "industries": ["retail"],
            "markets": [{"name": "Egypt", "relation": "serves"}], "target_customer_groups": ["g"],
        })
        await upload(db, ws)
        return ws

    result = fill(run(seed), FakeGraph(), profile_calls=calls)
    assert result.skipped_reason == "nothing is missing" and calls == []


def test_a_file_is_read_once_and_quarantined_or_unindexed_files_never(fill_on):
    async def seed(db):
        ws = await company(db, "Nile Foods")
        await upload(db, ws, name="blocked.pdf", guardrail="quarantined", content_hash="h2")
        await upload(db, ws, name="pending.pdf", status="uploaded", content_hash="h3")
        return ws

    ws = run(seed)
    assert fill(ws, FakeGraph()).skipped_reason == "no file left to read"

    run(lambda db: upload(db, ws))
    first = fill(ws, FakeGraph())
    assert len(first.documents_read) == 1
    run(lambda db: change(db, "DELETE FROM company_facts WHERE workspace_id = ?", ws))  # gaps again, same file
    assert fill(ws, FakeGraph()).skipped_reason == "no file left to read"
    assert rows("SELECT facts_added FROM company_document_reads WHERE workspace_id = ?", ws) == [{"facts_added": 3}]


def test_removing_a_file_drops_the_facts_it_gave_unless_edited(fill_on):
    graph = FakeGraph()

    async def seed(db):
        ws = await company(db, "Nile Foods")
        doc = await upload(db, ws)
        return ws, doc

    ws, doc = run(seed)
    fill(ws, graph)
    facts = run(lambda db: facts_repo.list_facts(db, ws, source_tier=SourceTier.UPLOADED_DOCUMENT))
    edited = facts[0].id
    run(lambda db: change(db, "UPDATE company_facts SET edited_by_user = 1 WHERE id = ?", edited))

    run(lambda db: fd.forget_document(db, ws, doc, drop_facts=True))
    left = run(lambda db: facts_repo.list_facts(db, ws, source_tier=SourceTier.UPLOADED_DOCUMENT))
    assert [f.id for f in left] == [edited]  # a person's edit is kept
    assert rows("SELECT * FROM company_document_reads WHERE workspace_id = ?", ws) == []


def test_the_fill_is_off_unless_both_switches_are_on(research_db_path, monkeypatch):
    monkeypatch.setattr(settings, "COMPANY_DOCUMENT_FILL", True)
    result = run(lambda db: fd.fill_from_documents("any"))
    assert result.skipped_reason and "off" in result.skipped_reason


def test_the_files_wait_until_the_website_search_has_finished(fill_on):
    async def seed(db):
        ws = await company(db, "Nile Foods")
        await company_repo.save_company(db, ws, {"website": "https://nilefoods.example"})
        await upload(db, ws)
        return ws

    ws = run(seed)
    assert fill(ws, FakeGraph()).skipped_reason == "waiting for the company research to run first"

    run_id = run(lambda db: runs_repo.create_research_run(db, workspace_id=ws, input={"seed_url": "https://nilefoods.example"})).id
    assert fill(ws, FakeGraph()).skipped_reason == "waiting for the company research run to finish"

    run(lambda db: runs_repo.finish_research_run(db, run_id, status=ResearchRunStatus.DONE))
    result = fill(ws, FakeGraph())
    assert result.skipped_reason is None and result.facts_added == 3
