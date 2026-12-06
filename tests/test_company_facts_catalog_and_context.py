"""Approved facts as the company's catalog, and as context the workers get before they research."""

from edrak.contracts import BusinessContext, CompanyProfile, ResearchTask, UseCase, WorkerType
from edrak.contracts.evidence import Evidence, SourceType
from edrak.graph.agent_context import PriorKnowledge, prior_knowledge_for_task
from edrak.graph.ingestion import company_facts as cf
from edrak.graph.ingestion.company_facts import CompanyFactRecord, publish_facts, retract_facts

WS = "workspace-a"


class Recorder:
    def __init__(self):
        self.calls = []

    def write(self, query, **params):
        self.calls.append((query, params))

    def write_batches(self, query, rows, **params):
        self.calls.append((query, {**params, "rows": list(rows)}))


def fact(fact_id, category, key, value, value_type="text"):
    return CompanyFactRecord(
        fact_id=fact_id, category=category, key=key, value=value, value_type=value_type,
        quote=f"{value} on the site", source_url="https://acme.example/p", source_tier="own_site", confidence="high",
    )


# ---------------------------------------------------------------------------- catalog


def test_pricing_technology_and_regulatory_facts_become_tracked_catalog_entities():
    rec = Recorder()
    publish_facts(rec, WS, "Acme", [
        fact("p1", "pricing", "pricing_plan", '["Basic", "Pro"]', value_type="list"),
        fact("t1", "technology", "integration", "Salesforce"),
        fact("r1", "regulatory", "license", "Central Bank payments licence"),
    ])
    by_target = {}
    for query, params in rec.calls:
        for label, rel in (("PricingPlan", "MONETIZES_VIA"), ("Feature", "INTEGRATES"), ("Regulation", "COMPLIES_WITH")):
            if f"MERGE (t:{label} " in query:
                assert f"[r:{rel} " in query
                assert "MERGE (w)-[k:TRACKS {fact_id: row.fact_id}]->(t)" in query  # later runs read them back
                by_target[label] = [r["name"] for r in params["rows"]]
    assert by_target == {
        "PricingPlan": ["Basic", "Pro"],
        "Feature": ["Salesforce"],
        "Regulation": ["Central Bank payments licence"],
    }


def test_segments_link_from_the_company_but_are_not_tracked():
    rec = Recorder()
    publish_facts(rec, WS, "Acme", [fact("s1", "customers", "customer_segment", "Small retailers")])
    query = next(q for q, _ in rec.calls if "MERGE (t:CustomerSegment " in q)
    assert "[r:SERVES " in query and "TRACKS" not in query


def test_relationship_names_match_the_run_catalog_the_retriever_reads():
    from edrak.graph.entities import OWNER_RELATIONSHIPS

    rules = {(r.target_label, r.relationship) for r in cf.LINK_RULES.values()}
    assert ("PricingPlan", OWNER_RELATIONSHIPS["PricingPlan"]) in rules
    assert ("Feature", OWNER_RELATIONSHIPS["Feature"]) in rules


def test_retracting_a_fact_removes_its_tracks_edges_and_orphaned_catalog_nodes():
    rec = Recorder()
    retract_facts(rec, WS, ["p1"])
    drop_tracks = next(p for q, p in rec.calls if "[k:TRACKS]" in q)
    assert drop_tracks == {"fact_ids": ["p1"], "ws": WS, "source": "company_research"}
    sweep = rec.calls[-1][1]
    assert {"PricingPlan", "Feature", "Regulation", "CustomerSegment"} <= set(sweep["labels"])


# ---------------------------------------------------------------------------- worker context


def evidence(category, text):
    return Evidence(
        evidence_id=f"company_fact:{text}", source_type=SourceType.WEB_PAGE, extracted_fact=text,
        source_url="https://acme.example/p", metadata={"category": category, "human_reviewed": True},
    )


class Retriever:
    def __init__(self, facts=None, fail=False):
        self.facts = facts or []
        self.fail = fail
        self.fact_reads = []

    def available(self):
        return True

    def find_findings(self, *_a, **_k):
        return []

    def signals(self, *_a, **_k):
        return []

    def open_gaps(self, *_a, **_k):
        return []

    def metric_history(self, *_a, **_k):
        return []

    def company_facts(self, workspace_id, **_k):
        if self.fail:
            raise RuntimeError("neo4j down")
        self.fact_reads.append(workspace_id)
        return list(self.facts)


def task(worker):
    return ResearchTask(
        parent_request_id="run-a", worker=worker, goal="Assess the company.", focus="pricing",
        company_profile=CompanyProfile(name="Acme", workspace_id=WS),
        business_context=BusinessContext(
            use_case=UseCase.COMPETITIVE_INTELLIGENCE, offering="Payments", markets=["Egypt"], competitors=[{"name": "Delta"}],
        ),
    )


FACTS = [
    evidence("leadership", "ceo: Amal Nasr"),
    evidence("pricing", "pricing plan: Basic, Pro"),
    evidence("locations", "headquarters: Cairo"),
]


def test_the_internal_worker_gets_every_approved_fact(monkeypatch):
    monkeypatch.setattr("edrak.graph.agent_context.effective_graph_workspace_id", lambda ws: ws)
    retriever = Retriever(FACTS)
    prior = prior_knowledge_for_task(task(WorkerType.INTERNAL_INTELLIGENCE), retriever=retriever)
    assert [e.extracted_fact for e in prior.company_facts] == [e.extracted_fact for e in FACTS]
    assert retriever.fact_reads == [WS]


def test_each_worker_gets_only_the_categories_it_needs(monkeypatch):
    monkeypatch.setattr("edrak.graph.agent_context.effective_graph_workspace_id", lambda ws: ws)
    competitor = prior_knowledge_for_task(task(WorkerType.COMPETITOR_INTELLIGENCE), retriever=Retriever(FACTS))
    market = prior_knowledge_for_task(task(WorkerType.MARKET_INTELLIGENCE), retriever=Retriever(FACTS))
    assert [e.extracted_fact for e in competitor.company_facts] == ["pricing plan: Basic, Pro"]
    assert [e.extracted_fact for e in market.company_facts] == ["headquarters: Cairo"]


def test_a_failing_fact_read_hides_nothing_else(monkeypatch):
    monkeypatch.setattr("edrak.graph.agent_context.effective_graph_workspace_id", lambda ws: ws)
    prior = prior_knowledge_for_task(task(WorkerType.INTERNAL_INTELLIGENCE), retriever=Retriever(fail=True))
    assert prior.company_facts == []


def test_the_prompt_shows_approved_facts_with_their_category_and_source():
    prior = PriorKnowledge(worker="internal_intelligence", company_facts=FACTS[:1])
    assert not prior.is_empty
    text = prior.as_prompt()
    assert "approved about the company itself" in text
    assert "- [leadership] ceo: Amal Nasr (source: https://acme.example/p)" in text


def test_a_founder_filed_under_history_still_links_to_the_person():
    rec = Recorder()
    publish_facts(rec, WS, "Acme", [fact("h1", "history", "founder", "Mona Farouk")])
    query = next(q for q, _ in rec.calls if "MERGE (t:Person " in q)
    assert "[r:FOUNDED_BY " in query
