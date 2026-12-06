"""API and database tests on an isolated database, uploads folder and vector store."""

from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from edrak.api.brief_builder import build_brief
from edrak.contracts import (
    BusinessContext,
    BusinessRequest,
    CompanyProfile,
    Evidence,
    EvidenceRef,
    Finding,
    OrchestrationResult,
    ResearchPlan,
    ResearchTask,
    RunStatus,
    SourceType,
    UseCase,
    WorkerResult,
    WorkerStatus,
    WorkerType,
)
from edrak.core.config import settings
from edrak.db import connection


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "EDRAK_DB_PATH", tmp_path / "edrak.db")
    monkeypatch.setattr(settings, "UPLOADS_PATH", tmp_path / "uploads")
    monkeypatch.setattr(settings, "VECTOR_STORE_PATH", tmp_path / "vectors")
    connection.reset_ready_cache()

    # Planning must not reach a real model in tests: the deterministic plan is used instead.
    from edrak.orchestration import planner

    def no_llm(self, request):
        raise RuntimeError("no model in tests")

    monkeypatch.setattr(planner.LlmPlanner, "plan", no_llm)
    yield tmp_path
    connection.reset_ready_cache()


@pytest.fixture
def client(isolated):
    from edrak.main import app

    with TestClient(app) as c:
        yield c


def _account(client: TestClient, name: str = "Layla Hassan") -> dict:
    email = f"user_{uuid.uuid4().hex[:8]}@example.com"
    resp = client.post(
        "/api/auth/create-account",
        json={"email": email, "password": "correct horse", "name": name, "workspace_name": f"{name} Co"},
    )
    assert resp.status_code == 200, resp.text
    return {"email": email, "password": "correct horse", **resp.json()}


def _poll_documents(client: TestClient, until=lambda docs: True, tries: int = 200) -> list[dict]:
    import time

    docs: list[dict] = []
    for _ in range(tries):
        docs = client.get("/api/documents").json()
        if until(docs):
            return docs
        time.sleep(0.1)
    return docs


# ------------------------------------------------------------------ auth


def test_create_account_session_and_sign_out(client):
    acct = _account(client)
    assert acct["user"]["email"] == acct["email"]
    assert acct["workspace"]["name"] == "Layla Hassan Co"
    assert acct["onboarding_complete"] is False

    assert client.post("/api/auth/session").status_code == 200
    assert client.post("/api/auth/sign-out").status_code == 200
    assert client.post("/api/auth/session").status_code == 401


def test_sign_in_rejects_a_wrong_password_and_requires_a_session(client):
    acct = _account(client)
    client.post("/api/auth/sign-out")
    assert client.get("/api/company").status_code == 401
    assert client.post("/api/auth/sign-in", json={"email": acct["email"], "password": "nope"}).status_code == 401
    ok = client.post("/api/auth/sign-in", json={"email": acct["email"].upper(), "password": acct["password"]})
    assert ok.status_code == 200
    assert client.get("/api/company").status_code == 200


def test_weak_password_and_duplicate_email(client):
    weak = client.post("/api/auth/create-account", json={"email": "a@example.com", "password": "short"})
    assert weak.status_code == 400 and weak.json()["detail"] == "weak_password"
    acct = _account(client)
    client.post("/api/auth/sign-out")
    dup = client.post("/api/auth/create-account", json={"email": acct["email"], "password": "long enough"})
    assert dup.status_code == 409


def test_passwords_are_argon2_and_sessions_are_stored_hashed(client, isolated):
    acct = _account(client)
    token = client.cookies.get("session_token")
    db = sqlite3.connect(isolated / "edrak.db")
    stored = db.execute("SELECT password_hash FROM users WHERE email = ?", (acct["email"],)).fetchone()[0]
    assert stored.startswith("$argon2id$")
    assert db.execute("SELECT count(*) FROM sessions WHERE token_hash = ?", (token,)).fetchone()[0] == 0


# ------------------------------------------------------------------ onboarding and company


def test_several_industries_and_customer_groups_and_markets_keep_their_relation(client):
    _account(client)
    client.put("/api/onboarding", json={
        "step": 3, "name": "Nile Ledger", "industries": ["fintech", "saas"], "target_customer_groups": ["SMEs in Egypt", "Freelancers"],
        "markets": [{"name": "Egypt", "relation": "serves"}, {"name": "Saudi Arabia", "relation": "considers"}]})
    p = client.get("/api/onboarding").json()["profile"]
    assert p["industries"] == ["fintech", "saas"] and p["industry"] == "fintech"
    assert p["target_customer_groups"] == ["SMEs in Egypt", "Freelancers"] and p["target_customers"] == "SMEs in Egypt, Freelancers"
    # The older company form sends market names only; "considering" must survive it.
    client.put("/api/company", json={"name": "Nile Ledger", "industry": "fintech", "markets": ["Egypt", "Saudi Arabia"]})
    p = client.get("/api/onboarding").json()["profile"]
    assert {m["name"]: m["relation"] for m in p["markets"]} == {"Egypt": "serves", "Saudi Arabia": "considers"}
    assert p["industries"] == ["fintech", "saas"]


def test_onboarding_saves_step_by_step_and_completes_only_when_ready(client):
    _account(client)
    got = client.get("/api/onboarding").json()
    assert got["step"] == 1 and got["completed"] is False

    client.put("/api/onboarding", json={"step": 2, "name": "Nile Ledger", "industry": "fintech"})
    early = client.post("/api/onboarding/complete")
    assert early.status_code == 422
    assert set(early.json()["detail"]["missing"]) == {"description", "offerings", "markets"}

    resp = client.put(
        "/api/onboarding",
        json={
            "step": 6,
            "description": "Payments for SMEs",
            "offerings": ["Invoicing", "Payroll"],
            "markets": [{"name": "Egypt", "relation": "serves"}, {"name": "Saudi Arabia", "relation": "considers"}],
            "competitors": [{"name": "Kanz Pay", "website": "kanzpay.example"}],
            "website": "nileledger.example",
            "links": [{"platform": "x", "url": "https://x.com/nileledger"}],
        },
    ).json()
    profile = resp["profile"]
    assert profile["website"] == "https://nileledger.example"
    assert [m["relation"] for m in profile["markets"]] == ["serves", "considers"]
    assert profile["competitors"][0]["name"] == "Kanz Pay"
    assert profile["competitors"][0]["website_domain"] == "kanzpay.example"

    done = client.post("/api/onboarding/complete")
    assert done.status_code == 200 and done.json()["completed"] is True
    assert client.post("/api/auth/session").json()["onboarding_complete"] is True


def test_company_get_and_put_keep_the_mvp_shape(client):
    _account(client)
    payload = {
        "name": "Nile Ledger",
        "aliases": ["NL"],
        "industry": "fintech",
        "description": "Payments.",
        "offerings": ["Invoicing"],
        "markets": ["Egypt"],
        "strategic_goals": "Grow in Egypt\nEnter KSA",
        "website": "https://nileledger.example",
        "socials": [{"link_id": "x", "platform": "linkedin", "url": "https://linkedin.com/company/nl"}],
    }
    data = client.put("/api/company", json=payload).json()
    assert data["completed"] is True
    assert data["markets"] == ["Egypt"]
    assert data["strategic_goals"] == "Grow in Egypt\nEnter KSA"
    assert data["socials"][0]["platform"] == "linkedin"


# ------------------------------------------------------------------ documents


def test_document_upload_indexes_in_the_background_and_can_be_viewed(client):
    _account(client)
    body = b"# Strategy\n\nWe plan to launch Arabic support in Q2.\n\n## Pricing\n\nEntry plan is 99 EGP."
    up = client.post("/api/documents", files=[("files", ("strategy.md", body, "text/markdown"))]).json()
    assert up["errors"] == [] and len(up["documents"]) == 1
    doc_id = up["documents"][0]["document_id"]

    docs = _poll_documents(client, until=lambda d: d and d[0]["status"] != "indexing")
    assert docs[0]["status"] == "indexed", docs[0]
    assert docs[0]["guardrail_status"] in ("clean", "flagged")

    preview = client.get(f"/api/documents/{doc_id}/preview").json()
    assert preview["view"] == "text" and "Arabic support" in preview["text"]
    assert len(preview["chunks"]) >= 1

    raw = client.get(f"/api/documents/{doc_id}/file")
    assert raw.status_code == 200 and raw.content == body

    assert client.delete(f"/api/documents/{doc_id}").status_code == 200
    assert client.get("/api/documents").json() == []


def test_uploads_are_checked_before_they_are_stored(client):
    _account(client)
    fake_pdf = client.post("/api/documents", files=[("files", ("report.pdf", b"MZ\x90\x00 not a pdf", "application/pdf"))]).json()
    assert fake_pdf["errors"][0]["code"] == "type_mismatch"
    exe = client.post("/api/documents", files=[("files", ("tool.exe", b"MZ", "application/octet-stream"))]).json()
    assert exe["errors"][0]["code"] == "unsupported_type"
    client.post("/api/documents", files=[("files", ("a.txt", b"hello world", "text/plain"))])
    dup = client.post("/api/documents", files=[("files", ("b.txt", b"hello world", "text/plain"))]).json()
    assert dup["errors"][0]["code"] == "duplicate"


def test_csv_upload_is_a_table_with_rows(client):
    _account(client)
    csv_bytes = b"ticket,topic\n1,Arabic replies\n2,Slow handoff\n3,Arabic replies\n"
    up = client.post("/api/documents", files=[("files", ("tickets.csv", csv_bytes, "text/csv"))]).json()
    doc_id = up["documents"][0]["document_id"]
    docs = _poll_documents(client, until=lambda d: d and d[0]["status"] != "indexing")
    assert docs[0]["kind"] == "table" and docs[0]["size"] == {"unit": "rows", "value": 3}
    preview = client.get(f"/api/documents/{doc_id}/preview").json()
    assert preview["view"] == "table" and preview["sheets"][0]["columns"] == ["ticket", "topic"]


def test_a_company_profile_json_fills_an_empty_profile(client):
    _account(client)
    profile = {"name": "Nile Fintech", "products": ["NileCore"], "tam": {"core_market": "North Africa"}}
    client.post("/api/documents", files=[("files", ("profile.json", json.dumps(profile).encode(), "application/json"))])
    _poll_documents(client, until=lambda d: d and d[0]["status"] != "indexing")
    company = client.get("/api/company").json()
    assert company["name"] == "Nile Fintech"
    assert company["offerings"] == ["NileCore"]
    assert company["markets"] == ["North Africa"]


def test_pdf_pages_are_counted(client):
    import pypdf

    _account(client)
    writer = pypdf.PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.add_blank_page(width=100, height=100)
    buf = io.BytesIO()
    writer.write(buf)
    client.post("/api/documents", files=[("files", ("blank.pdf", buf.getvalue(), "application/pdf"))])
    docs = _poll_documents(client, until=lambda d: d and d[0]["status"] != "indexing")
    # A PDF with no text cannot be indexed, and says why.
    assert docs[0]["status"] == "failed"
    assert "No text" in docs[0]["error_message"]
    assert docs[0]["size"] == {"unit": "pages", "value": 2}


# ------------------------------------------------------------------ analyses


FORM = {
    "use_case": "competitive_intelligence",
    "goal": "How do we compare with Kanz Pay on SME invoicing?",
    "competitors": ["Kanz Pay", "Sada"],
    "market": "Egypt",
    "offering": "",
    "target_customers": "SMEs",
    "focus": ["features", "pricing"],
    "time_window_days": 90,
    "sources": {"internal_files": True, "competitor_web": True, "news_open_data": False, "reviews_social": True},
    "repeat_weekly": False,
}


def test_draft_reject_redraft_and_approve_once(client, monkeypatch):
    _account(client)
    from edrak.api.run_manager import run_manager

    started: list[str] = []

    async def fake_start(analysis_id, *, user_id, approver_name, auto=False):
        started.append(analysis_id)

    monkeypatch.setattr(run_manager, "start_run", fake_start)

    draft = client.post("/api/analyses/draft", json={"form": FORM}).json()
    aid = draft["analysis_id"]
    assert draft["status"] == "awaiting_approval"
    workers = {t["worker"] for t in draft["plan"]["tasks"]}
    assert workers == {"internal_intelligence", "competitor_intelligence", "customer_trends"}
    # The market is not a competitor.
    assert draft["request"]["business_context"]["targets"] == ["Kanz Pay", "Sada"]

    assert any(a["analysis_id"] == aid for a in client.get("/api/analyses").json())

    assert client.post(f"/api/analyses/{aid}/reject", json={"reason": "Add pricing for Sada"}).status_code == 200
    detail = client.get(f"/api/analyses/{aid}").json()
    assert detail["status"] == "draft" and detail["rejection_reason"] == "Add pricing for Sada"

    redraft = client.post("/api/analyses/draft", json={"form": FORM, "analysis_id": aid}).json()
    assert redraft["status"] == "awaiting_approval"
    assert redraft["request"]["extras"]["rejected_plan_feedback"] == "Add pricing for Sada"

    assert client.post(f"/api/analyses/{aid}/approve").status_code == 200
    assert client.post(f"/api/analyses/{aid}/approve").status_code == 409
    assert started == [aid]


def test_delete_analysis_removes_its_database_records_and_brief(client, isolated):
    from edrak.db.repositories import analyses as analyses_repo
    from edrak.db.repositories import briefs as briefs_repo
    from edrak.db.repositories import runs as runs_repo

    account = _account(client)
    aid = client.post("/api/analyses/draft", json={"form": FORM}).json()["analysis_id"]
    user_id = account["user"]["user_id"]
    workspace_id = account["workspace"]["workspace_id"]

    async def create_run_and_brief(request_id):
        async with connection.get_db() as db:
            plan = await analyses_repo.current_plan(db, request_id)
            assert plan is not None
            assert await analyses_repo.approve_plan(db, plan["plan_id"], user_id=user_id)
            await runs_repo.create_run(db, request_id=request_id, plan_id=plan["plan_id"], triggered_by=user_id)

            cursor = await db.execute(
                "SELECT task_id FROM research_tasks WHERE parent_request_id = ? LIMIT 1", (request_id,)
            )
            task_id = (await cursor.fetchone())[0]
            await db.execute("UPDATE runs SET status = 'completed' WHERE request_id = ?", (request_id,))
            await db.execute("UPDATE business_requests SET status = 'completed' WHERE request_id = ?", (request_id,))
            saved = await briefs_repo.save_brief(
                db, workspace_id=workspace_id, request_id=request_id, requested_by=user_id,
                build=lambda bid, no: {
                    "brief_id": bid, "brief_no": no, "title": "Test brief", "use_case": "competitive_intelligence",
                    "summary": {}, "evidence": [], "lenses": [], "options": [],
                },
            )
            await db.execute(
                "INSERT INTO brief_search (brief_id, kind, ref_id, card_version, text) VALUES (?, 'claim', 'claim-1', 1, 'data')",
                (saved["id"],),
            )
            await db.execute(
                "INSERT INTO metrics (request_id, entity, value_text) VALUES (?, 'Acme', '10')", (request_id,)
            )
            await db.execute(
                "INSERT INTO metric_conflicts (request_id, entity, low, high, metric_uids) VALUES (?, 'Acme', 1, 2, '[]')",
                (request_id,),
            )
            await db.execute(
                "INSERT INTO requirement_outcomes (request_id, task_id, metric_id, entity, status) "
                "VALUES (?, ?, 'revenue', 'Acme', 'gap')",
                (request_id, task_id),
            )
            await db.commit()
            return saved["id"]

    brief_id = asyncio.run(create_run_and_brief(aid))

    deleted = client.delete(f"/api/analyses/{aid}")
    assert deleted.status_code == 200
    assert deleted.json() == {"status": "deleted"}
    assert all(row["analysis_id"] != aid for row in client.get("/api/analyses").json())
    assert client.get(f"/api/analyses/{aid}").status_code == 404

    db = sqlite3.connect(isolated / "edrak.db")
    for table, column in (
        ("business_requests", "request_id"), ("runs", "request_id"), ("briefs", "request_id"),
        ("research_plans", "request_id"), ("decisions", "brief_id"), ("evidence_snapshots", "brief_id"),
        ("metrics", "request_id"), ("metric_conflicts", "request_id"), ("requirement_outcomes", "request_id"),
        ("brief_search", "brief_id"),
    ):
        value = aid if column != "brief_id" else brief_id
        assert db.execute(f"SELECT count(*) FROM {table} WHERE {column} = ?", (value,)).fetchone()[0] == 0
    assert db.execute(
        "SELECT count(*) FROM audit_log WHERE action = 'analysis.deleted' AND target_id = ?", (aid,)
    ).fetchone()[0] == 1

    decided_aid = client.post("/api/analyses/draft", json={"form": FORM}).json()["analysis_id"]
    decided_brief_id = asyncio.run(create_run_and_brief(decided_aid))
    decision = client.post(f"/api/briefs/{decided_brief_id}/decision", json={"title": "Proceed"})
    assert decision.status_code == 200
    decided_deleted = client.delete(f"/api/analyses/{decided_aid}")
    assert decided_deleted.status_code == 200
    assert client.get(f"/api/analyses/{decided_aid}").status_code == 404
    assert db.execute(
        "SELECT count(*) FROM evidence_snapshots WHERE brief_id = ?", (decided_brief_id,)
    ).fetchone()[0] == 0
    assert db.execute(
        "SELECT count(*) FROM sqlite_master WHERE type = 'trigger' "
        "AND name IN ('evidence_snapshots_no_delete', 'evidence_snapshot_items_no_delete')"
    ).fetchone()[0] == 2


def test_delete_analysis_cancels_a_running_run(client):
    from edrak.db.repositories import analyses as analyses_repo
    from edrak.db.repositories import runs as runs_repo

    account = _account(client)
    aid = client.post("/api/analyses/draft", json={"form": FORM}).json()["analysis_id"]

    async def start_run():
        async with connection.get_db() as db:
            plan = await analyses_repo.current_plan(db, aid)
            assert plan is not None
            assert await analyses_repo.approve_plan(db, plan["plan_id"], user_id=account["user"]["user_id"])
            await runs_repo.create_run(
                db, request_id=aid, plan_id=plan["plan_id"], triggered_by=account["user"]["user_id"]
            )

    asyncio.run(start_run())
    response = client.delete(f"/api/analyses/{aid}")
    assert response.status_code == 200
    assert client.get(f"/api/analyses/{aid}").status_code == 404


def test_another_workspace_cannot_see_an_analysis(client):
    _account(client, "Owner One")
    aid = client.post("/api/analyses/draft", json={"form": FORM}).json()["analysis_id"]
    client.post("/api/auth/sign-out")
    _account(client, "Owner Two")
    assert client.get(f"/api/analyses/{aid}").status_code == 404
    assert client.get(f"/api/analyses/{aid}/run").status_code == 404
    assert client.post(f"/api/analyses/{aid}/approve").status_code == 404
    assert client.delete(f"/api/analyses/{aid}").status_code == 404
    assert all(a["analysis_id"] != aid for a in client.get("/api/analyses").json())


# ------------------------------------------------------------------ schema rules


def _seed_run(db_path: Path) -> tuple[str, str, str]:
    """A workspace, an approved plan with one task, and a run. Returns (workspace, request, task)."""
    from edrak.db.repositories import analyses as analyses_repo
    from edrak.db.repositories import auth as auth_repo
    from edrak.db.repositories import runs as runs_repo

    async def go():
        async with connection.get_db() as db:
            _, ws = await auth_repo.create_account(
                db, email=f"{uuid.uuid4().hex[:6]}@x.com", password_hash="x", full_name="A", job_title=None,
                workspace_name="W",
            )
            req = BusinessRequest(goal="g", company_profile=CompanyProfile(name="Acme"),
                                  business_context=BusinessContext(use_case=UseCase.COMPETITIVE_INTELLIGENCE))
            await analyses_repo.create_request(
                db, request=req, workspace_id=ws["id"], created_by=ws["owner_id"], title="T", form={}, competitors=[],
                markets=[], offering=None, target_customers=None, allowed_source_types=["web_search"],
            )
            task = ResearchTask(parent_request_id=req.request_id, worker=WorkerType.COMPETITOR_INTELLIGENCE,
                                goal="g", focus="f", company_profile=req.company_profile,
                                business_context=req.business_context)
            plan = ResearchPlan(request_id=req.request_id, tasks=[task])
            await analyses_repo.save_plan(db, plan)
            assert await analyses_repo.approve_plan(db, plan.plan_id, user_id=ws["owner_id"])
            await runs_repo.create_run(db, request_id=req.request_id, plan_id=plan.plan_id, triggered_by=ws["owner_id"])
            return ws["id"], req.request_id, task.task_id

    return asyncio.run(go())


def test_results_are_normalized_and_numbered(isolated):
    from edrak.db.repositories import results as results_repo

    ws, request_id, task_id = _seed_run(isolated / "edrak.db")
    ev = [Evidence(source_type=SourceType.PRICING_PAGE, extracted_fact=f"fact {i}", source_url=f"https://x/{i}") for i in range(3)]
    result = WorkerResult(
        task_id=task_id, worker=WorkerType.COMPETITOR_INTELLIGENCE, status=WorkerStatus.COMPLETED,
        evidence=ev,
        findings=[Finding(statement="Kanz Pay has a free tier", evidence_refs=[EvidenceRef(evidence_id=ev[0].evidence_id)])],
    )

    async def go():
        async with connection.get_db() as db:
            assert await results_repo.write_worker_result(db, request_id, result)
            assert not await results_repo.write_worker_result(db, request_id, result)  # same attempt twice
            numbers = await results_repo.evidence_numbers(db, request_id)
            assert sorted(numbers.values()) == [1, 2, 3]
            loaded = await results_repo.load_worker_results(db, request_id)
            assert loaded[0].findings[0].evidence_ids == [ev[0].evidence_id]
            # Evidence is a record of what was retrieved.
            with pytest.raises(Exception):
                await db.execute("UPDATE evidence SET extracted_fact = 'changed' WHERE request_id = ?", (request_id,))

    asyncio.run(go())


def test_a_run_needs_an_approved_plan_and_no_evidence_cannot_carry_findings(isolated):
    ws, request_id, task_id = _seed_run(isolated / "edrak.db")
    db = sqlite3.connect(isolated / "edrak.db")
    db.execute("PRAGMA foreign_keys = ON")
    db.execute(
        "INSERT INTO worker_results (task_id, attempt, worker, request_id, status) VALUES (?, 2, 'competitor_intelligence', ?, 'no_evidence')",
        (task_id, request_id),
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO findings (task_id, attempt, request_id, statement) VALUES (?, 2, ?, 'x')", (task_id, request_id)
        )
    # A second plan version that was never approved cannot be run.
    plan_id = db.execute("SELECT plan_id FROM runs WHERE request_id = ?", (request_id,)).fetchone()[0]
    db.execute("UPDATE research_plans SET status = 'superseded' WHERE plan_id = ?", (plan_id,))
    db.execute("DELETE FROM worker_results")
    db.execute("DELETE FROM runs")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO runs (request_id, plan_id) VALUES (?, ?)", (request_id, plan_id))


def test_brief_numbers_are_per_workspace(isolated):
    from edrak.db.repositories import briefs as briefs_repo

    ws, request_id, _ = _seed_run(isolated / "edrak.db")

    async def go():
        async with connection.get_db() as db:
            saved = await briefs_repo.save_brief(
                db, workspace_id=ws, request_id=request_id, requested_by=None,
                build=lambda bid, no: {"brief_id": bid, "brief_no": no, "title": "T", "use_case": "competitive_intelligence",
                                       "summary": {"found": [{"text": "Hello"}]}, "evidence": [], "lenses": []},
            )
            assert saved["number"] == 1 and saved["document"]["brief_no"] == 1
            row = await briefs_repo.get_brief(db, saved["id"], ws)
            assert row["summary"] == "Hello"
            with pytest.raises(Exception):
                await db.execute("UPDATE briefs SET title = 'changed' WHERE id = ?", (saved["id"],))

    asyncio.run(go())


def test_brief_read_uses_latest_immutable_revision(client, isolated):
    from edrak.db.repositories import analyses as analyses_repo
    from edrak.db.repositories import briefs as briefs_repo
    from edrak.db.repositories import runs as runs_repo

    account = _account(client)
    aid = client.post("/api/analyses/draft", json={"form": FORM}).json()["analysis_id"]
    user_id = account["user"]["user_id"]
    workspace_id = account["workspace"]["workspace_id"]

    async def create_brief_and_revision():
        async with connection.get_db() as db:
            plan = await analyses_repo.current_plan(db, aid)
            assert plan is not None
            assert await analyses_repo.approve_plan(db, plan["plan_id"], user_id=user_id)
            await runs_repo.create_run(db, request_id=aid, plan_id=plan["plan_id"], triggered_by=user_id)
            saved = await briefs_repo.save_brief(
                db,
                workspace_id=workspace_id,
                request_id=aid,
                requested_by=user_id,
                build=lambda brief_id, number: {
                    "brief_id": brief_id,
                    "brief_no": number,
                    "title": "Test brief",
                    "use_case": "competitive_intelligence",
                    "summary_text": "Original snapshot",
                    "synthesis": {"statement": "Original snapshot"},
                    "evidence": [],
                    "lenses": [],
                    "cards": {},
                },
            )
            revision_document = {
                **saved["document"],
                "synthesis": {"statement": "Updated synthesis"},
            }
            revision = await briefs_repo.save_revision(
                db,
                saved["id"],
                revision_document,
                reason="Stage results refreshed",
            )
            original = await briefs_repo.get_brief_version(db, saved["id"], 1, workspace_id)
            assert original["document"]["synthesis"]["statement"] == "Original snapshot"
            return saved["id"], revision["version"]

    brief_id, revision = asyncio.run(create_brief_and_revision())
    response = client.get(f"/api/briefs/{brief_id}")

    # Versioned revisions (schema_v5): the original brief is version 1, the first revision is 2.
    assert revision == 2
    assert response.status_code == 200
    assert response.json()["revision_number"] == 1
    assert response.json()["synthesis"]["statement"] == "Updated synthesis"
def test_brief_revision_preserves_original_snapshot(isolated):
    from types import SimpleNamespace

    from edrak.api.routers.briefs import get_brief as read_brief_api
    from edrak.api.routers.briefs import get_brief_revisions
    from edrak.db.repositories import briefs as briefs_repo

    ws, request_id, _ = _seed_run(isolated / "edrak.db")

    async def go():
        async with connection.get_db() as db:
            original = await briefs_repo.save_brief(
                db, workspace_id=ws, request_id=request_id, requested_by=None,
                build=lambda bid, no: {
                    "brief_id": bid, "brief_no": no, "title": "T", "use_case": "competitive_intelligence",
                    "summary": {"found": [{"text": "Original"}]}, "options": [], "evidence": [], "lenses": [],
                },
            )
            revised_document = {
                **original["document"],
                "summary": {"found": [{"text": "Recovered"}]},
                "options": [{"key": "A", "title": "Lead"}],
            }
            revision = await briefs_repo.save_revision(
                db, original["id"], revised_document, reason="Recovered Decision Analysis",
            )
            latest = await briefs_repo.get_brief(db, original["id"], ws)
            version_one = await briefs_repo.get_brief_version(db, original["id"], 1, ws)
            version_two = await briefs_repo.get_brief_version(db, original["id"], 2, ws)
            history = await briefs_repo.list_revisions(db, original["id"])
            session = SimpleNamespace(workspace=SimpleNamespace(workspace_id=ws))
            latest_api = await read_brief_api(
                original["id"], version=None, session=session, db=db
            )
            version_one_api = await read_brief_api(
                original["id"], version=1, session=session, db=db
            )
            history_api = await get_brief_revisions(
                original["id"], session=session, db=db
            )

            assert revision["version"] == 2
            assert latest["document"]["options"] == [{"key": "A", "title": "Lead"}]
            assert latest["revision"]["version"] == 2
            assert version_one["document"]["options"] == []
            assert version_one["document"]["summary"]["found"][0]["text"] == "Original"
            assert version_two["revision"]["reason"] == "Recovered Decision Analysis"
            assert [entry["version"] for entry in history] == [1, 2]
            assert latest_api["options"] == [{"key": "A", "title": "Lead"}]
            assert latest_api["latest_revision_version"] == 2
            assert version_one_api["options"] == []
            assert [entry["version"] for entry in history_api] == [1, 2]
            with pytest.raises(sqlite3.IntegrityError, match="cannot be changed"):
                await db.execute(
                    "UPDATE brief_revisions SET reason = 'changed' WHERE brief_id = ? AND version = 2",
                    (original["id"],),
                )
            await db.rollback()

    asyncio.run(go())


# ------------------------------------------------------------------ migration from v1


V1_SCHEMA = """
CREATE TABLE workspaces (workspace_id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE users (user_id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, name TEXT NOT NULL, title TEXT, workspace_id TEXT NOT NULL);
CREATE TABLE sessions (token TEXT PRIMARY KEY, user_id TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE company_profiles (workspace_id TEXT PRIMARY KEY, fields_json TEXT NOT NULL, completed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE company_documents (document_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, filename TEXT NOT NULL, size_json TEXT, status TEXT NOT NULL DEFAULT 'indexing', created_at TEXT NOT NULL);
CREATE TABLE analyses (analysis_id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, title TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft', form_json TEXT NOT NULL, request_json TEXT NOT NULL, plan_json TEXT, rejection_reason TEXT, brief_no INTEGER, updated_at TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE runs (analysis_id TEXT PRIMARY KEY, approved_at TEXT NOT NULL, approved_by TEXT NOT NULL, started_at TEXT, finished_at TEXT, state TEXT NOT NULL DEFAULT 'running', stage TEXT NOT NULL DEFAULT 'plan', result_json TEXT, cancelled_at TEXT);
CREATE TABLE briefs (brief_id TEXT PRIMARY KEY, analysis_id TEXT NOT NULL, brief_no INTEGER NOT NULL, brief_json TEXT NOT NULL, created_at TEXT NOT NULL);
"""


def test_a_v1_database_is_migrated_and_old_passwords_still_work(isolated, monkeypatch):
    import hashlib

    path = isolated / "edrak.db"
    old = sqlite3.connect(path)
    old.executescript(V1_SCHEMA)
    old.execute("INSERT INTO workspaces VALUES ('ws-1', 'Acme')")
    sha = hashlib.sha256(b"edrak-demo").hexdigest()
    old.execute("INSERT INTO users VALUES ('u1', 'a@x.com', ?, 'Ann', 'CEO', 'ws-1')", (sha,))
    old.execute("INSERT INTO users VALUES ('u2', 'b@x.com', ?, 'Bob', NULL, 'ws-1')", (sha,))
    old.execute("INSERT INTO company_profiles VALUES ('ws-1', ?, 1)", (json.dumps({"name": "Acme", "offerings": ["Widget"], "markets": ["Egypt"]}),))

    request = BusinessRequest(request_id="a1", goal="Compare", company_profile=CompanyProfile(name="Acme"),
                              business_context=BusinessContext(use_case=UseCase.COMPETITIVE_INTELLIGENCE, targets=["Beta"]))
    task = ResearchTask(parent_request_id="a1", worker=WorkerType.COMPETITOR_INTELLIGENCE, goal="g", focus="f",
                        company_profile=request.company_profile, business_context=request.business_context)
    plan = ResearchPlan(request_id="a1", tasks=[task])
    ev = Evidence(source_type=SourceType.NEWS_ARTICLE, extracted_fact="Beta raised prices")
    result = OrchestrationResult(request_id="a1", status=RunStatus.COMPLETED, plan=plan, results=[
        WorkerResult(task_id=task.task_id, worker=task.worker, status=WorkerStatus.COMPLETED, evidence=[ev],
                     findings=[Finding(statement="Beta is pricier", evidence_refs=[EvidenceRef(evidence_id=ev.evidence_id)])]),
    ])
    old.execute(
        "INSERT INTO analyses VALUES ('a1', 'ws-1', 'Compare', 'completed', ?, ?, ?, NULL, 4, '2026-01-01', '2026-01-01')",
        (json.dumps({"use_case": "competitive_intelligence", "competitors": ["Beta"], "sources": {"competitor_web": True}}),
         request.model_dump_json(), plan.model_dump_json()),
    )
    old.execute("INSERT INTO runs VALUES ('a1', '2026-01-01', 'Ann', '2026-01-01', '2026-01-02', 'completed', 'brief', ?, NULL)",
                (result.model_dump_json(),))
    old.execute("INSERT INTO briefs VALUES ('b1', 'a1', 4, ?, '2026-01-02')", (json.dumps({"title": "Compare", "lenses": []}),))
    old.commit()
    old.close()

    from edrak.main import app

    with TestClient(app) as client:
        assert (isolated / "edrak.v1.bak.db").exists()
        signed = client.post("/api/auth/sign-in", json={"email": "a@x.com", "password": "edrak-demo"})
        assert signed.status_code == 200
        assert signed.json()["workspace"]["name"] == "Acme"
        assert signed.json()["onboarding_complete"] is True
        brief = client.get("/api/briefs/b1").json()
        assert brief["brief_no"] == 4
        analyses = client.get("/api/analyses").json()
        assert analyses[0]["status"] == "completed" and analyses[0]["brief_id"] == "b1"
        client.post("/api/auth/sign-out")
        bob = client.post("/api/auth/sign-in", json={"email": "b@x.com", "password": "edrak-demo"}).json()
        assert bob["workspace"]["name"] == "Bob's workspace" and bob["onboarding_complete"] is False

    db = sqlite3.connect(path)
    assert db.execute("SELECT password_hash FROM users WHERE id = 'u1'").fetchone()[0].startswith("$argon2id$")
    assert db.execute("SELECT count(*) FROM findings").fetchone()[0] == 1
    assert db.execute("SELECT display_no FROM evidence").fetchone()[0] == 1


# ------------------------------------------------------------------ brief builder


def test_brief_builder():
    req = BusinessRequest(
        request_id="req-test-1",
        goal="Test strategic goal",
        company_profile=CompanyProfile(name="Acme"),
        business_context=BusinessContext(use_case=UseCase.COMPETITIVE_INTELLIGENCE),
    )
    task = ResearchTask(
        parent_request_id=req.request_id, worker=WorkerType.COMPETITOR_INTELLIGENCE, goal="Study competitor",
        focus="Pricing", company_profile=req.company_profile, business_context=req.business_context,
    )
    plan = ResearchPlan(request_id=req.request_id, tasks=[task])
    ev = Evidence(source_type=SourceType.PRICING_PAGE, extracted_fact="Entry plan is $10")
    wresult = WorkerResult(task_id=task.task_id, worker=task.worker, status=WorkerStatus.COMPLETED, evidence=[ev])
    oresult = OrchestrationResult(request_id=req.request_id, status=RunStatus.COMPLETED, plan=plan, results=[wresult])

    brief = build_brief(
        brief_id="brief-test-1", brief_no=1, analysis_id=req.request_id, analysis_title="Test Analysis",
        title="Test Brief Title", use_case="competitive_intelligence", created_at="2026-10-10T12:00:00Z",
        requested_by="Strategy Lead", request=req, orchestration=oresult, verification=None,
        evidence_numbers={(task.task_id, 1, ev.evidence_id): 7},
    )
    assert brief["brief_id"] == "brief-test-1"
    assert len(brief["lenses"]) == 1
    assert brief["evidence"][0]["display_no"] == 7
    assert "summary" in brief and "options" in brief


# ------------------------------------------------------------------ competitor discovery


FOUND = [{
    "name": "Kanz Pay", "website": "https://kanzpay.example", "reason": "Sells SME invoicing in Egypt.",
    "confidence": 0.8, "evidence_urls": ["https://news.example/a"],
    "links": [{"platform": "x", "url": "https://x.com/kanzpay", "verified": True, "found_on_url": "https://kanzpay.example"}],
}]


def _complete_profile(client):
    client.put("/api/onboarding", json={
        "name": "Nile Ledger", "description": "Invoicing for SMEs", "offerings": ["Invoicing"],
        "markets": [{"name": "Egypt", "relation": "serves"}],
    })


def test_discover_suggests_competitors_without_saving_them(client, monkeypatch):
    from edrak.agents.competitor_intelligence import discovery

    seen = {}

    def fake(**kwargs):
        seen.update(kwargs)
        return FOUND

    monkeypatch.setattr(discovery, "discover_competitors", fake)
    _account(client)
    _complete_profile(client)
    got = client.post("/api/entities/discover", json={"limit": 3}).json()
    assert got[0]["name"] == "Kanz Pay" and got[0]["links"][0]["platform"] == "x"
    assert seen["company"] == "Nile Ledger" and seen["markets"] == ["Egypt"]
    assert client.get("/api/entities?kind=competitor").json() == []

    # Accepting one in onboarding saves it with its official socials.
    client.put("/api/onboarding", json={"competitors": [{**got[0], "discovered_by": "agent"}]})
    tracked = client.get("/api/entities?kind=competitor").json()
    assert tracked[0]["discovered_by"] == "agent"
    links = {l["platform"]: l["url"] for l in tracked[0]["links"]}
    assert links == {"website": "https://kanzpay.example", "x": "https://x.com/kanzpay"}


def test_discover_reports_missing_search_configuration(client, monkeypatch):
    from edrak.agents.competitor_intelligence import discovery

    # A model key, but no search provider: neither key nor a local OpenSERP.
    search_keys = {"SERPER_API_KEY", "TAVILY_API_KEY"}
    monkeypatch.setattr(
        discovery, "provider_key", lambda name, *a, **k: ("", name) if name in search_keys else ("model-key", name)
    )
    monkeypatch.delenv("OPENSERP_URL", raising=False)
    _account(client)
    _complete_profile(client)

    response = client.post("/api/entities/discover", json={"limit": 3})

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "competitor_discovery_not_configured"
    assert "SERPER_API_KEY or TAVILY_API_KEY" in response.json()["detail"]["message"]


def test_a_plan_uses_tracked_competitors_and_discovers_only_when_there_are_none(client, monkeypatch):
    from edrak.api import analysis_service
    from edrak.api.routers import analyses as analyses_router

    calls = []

    def fake_discover(company, markets, offering):
        calls.append(markets)
        return [{**{k: FOUND[0][k] for k in ("name", "website")}, "entity_id": None,
                 "social_accounts": [{"platform": "x", "url": "https://x.com/kanzpay"}], "discovered_by": "agent",
                 "discovery_reason": FOUND[0]["reason"], "discovery_confidence": 0.8, "links": FOUND[0]["links"]}]

    monkeypatch.setattr(analyses_router, "discover_for", fake_discover)
    _account(client)
    _complete_profile(client)
    form = {**FORM, "competitors": [], "market": ""}

    draft = client.post("/api/analyses/draft", json={"form": form}).json()
    ctx = draft["request"]["business_context"]
    assert calls == [["Egypt"]]
    assert ctx["targets"] == ["Kanz Pay"] and ctx["competitors"][0]["discovered_by"] == "agent"
    assert ctx["competitors"][0]["social_accounts"] == [{"platform": "x", "url": "https://x.com/kanzpay"}]
    assert ctx["markets"] == ["Egypt"]
    assert client.get("/api/entities?kind=competitor").json()[0]["name"] == "Kanz Pay"

    # Now that one is tracked, the next plan uses it without searching again.
    again = client.post("/api/analyses/draft", json={"form": form}).json()
    assert again["request"]["business_context"]["targets"] == ["Kanz Pay"]
    assert len(calls) == 1


def test_a_brief_can_be_deleted_unless_a_decision_locked_it(client):
    from edrak.db.repositories import analyses as analyses_repo
    from edrak.db.repositories import briefs as briefs_repo
    from edrak.db.repositories import runs as runs_repo

    from edrak.db.repositories import analyses as analyses_repo
    from edrak.db.repositories import briefs as briefs_repo
    from edrak.db.repositories import runs as runs_repo

    acct = _account(client)
    ws = acct["workspace"]["workspace_id"]
    user = acct["user"]["user_id"]

    async def seed() -> tuple[str, str]:
        async with connection.get_db() as db:
            req = BusinessRequest(
                goal="g", company_profile=CompanyProfile(name="Acme"),
                business_context=BusinessContext(use_case=UseCase.COMPETITIVE_INTELLIGENCE),
            )
            await analyses_repo.create_request(
                db, request=req, workspace_id=ws, created_by=user, title="Pricing", form={}, competitors=[],
                markets=[], offering=None, target_customers=None, allowed_source_types=["web_search"], status="completed",
            )
            task = ResearchTask(
                parent_request_id=req.request_id, worker=WorkerType.COMPETITOR_INTELLIGENCE, goal="g", focus="f",
                company_profile=req.company_profile, business_context=req.business_context,
            )
            plan = ResearchPlan(request_id=req.request_id, tasks=[task])
            await analyses_repo.save_plan(db, plan)
            assert await analyses_repo.approve_plan(db, plan.plan_id, user_id=user)
            await runs_repo.create_run(db, request_id=req.request_id, plan_id=plan.plan_id, triggered_by=user)
            saved = await briefs_repo.save_brief(
                db, workspace_id=ws, request_id=req.request_id, requested_by=user,
                build=lambda bid, no: {
                    "brief_id": bid, "brief_no": no, "title": "Pricing brief", "use_case": "competitive_intelligence",
                    "summary": {"found": [{"text": "Prices moved"}]}, "evidence": [], "lenses": [],
                },
            )
            brief_id = saved["id"]
            await db.execute(
                "INSERT INTO brief_cards (id, brief_id, card_key, version, component) VALUES ('card-1', ?, 'summary', 1, 'prose')",
                (brief_id,),
            )
            await db.execute(
                "INSERT INTO brief_cards (id, brief_id, card_key, version, component, supersedes_id) VALUES ('card-2', ?, 'summary', 2, 'prose', 'card-1')",
                (brief_id,),
            )
            await db.execute(
                "INSERT INTO action_plans (id, brief_id, workspace_id, option_key, version, status, document) VALUES ('plan-1', ?, ?, 'A', 1, 'draft', '{}')",
                (brief_id, ws),
            )
            await db.execute(
                "INSERT INTO brief_search (brief_id, kind, ref_id, card_version, text) VALUES (?, 'card', 'summary', 1, 'Prices moved')",
                (brief_id,),
            )
            await db.execute(
                "INSERT INTO notifications (id, workspace_id, user_id, kind, title, brief_id) VALUES ('note-1', ?, ?, 'brief_ready', 'Ready', ?)",
                (ws, user, brief_id),
            )
            await db.execute(
                "INSERT INTO chat_threads (id, workspace_id, user_id, kind, scope, brief_id) VALUES ('thread-1', ?, ?, 'ask_edrak', 'brief', ?)",
                (ws, user, brief_id),
            )
            await db.commit()
            return brief_id, req.request_id

    brief_id, request_id = asyncio.run(seed())
    deleted = client.delete(f"/api/briefs/{brief_id}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"status": "deleted"}
    assert client.get(f"/api/briefs/{brief_id}").status_code == 404
    assert client.get("/api/reports").json() == []
    analyses = client.get("/api/analyses").json()
    assert analyses[0]["analysis_id"] == request_id
    assert analyses[0]["brief_id"] is None

    db = sqlite3.connect(settings.EDRAK_DB_PATH)
    db.row_factory = sqlite3.Row
    assert db.execute("SELECT count(*) FROM briefs").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM brief_cards").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM action_plans").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM brief_search").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM notifications").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM chat_threads").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM business_requests").fetchone()[0] == 1
    assert db.execute("SELECT action FROM audit_log WHERE target_id = ?", (brief_id,)).fetchone()[0] == "brief.deleted"

    async def lock_another() -> str:
        async with connection.get_db() as conn:
            saved = await briefs_repo.save_brief(
                conn, workspace_id=ws, request_id=request_id, requested_by=user,
                build=lambda bid, no: {
                    "brief_id": bid, "brief_no": no, "title": "Pricing brief", "use_case": "competitive_intelligence",
                    "summary": {"found": [{"text": "Still true"}]}, "evidence": [], "lenses": [],
                },
            )
            await conn.execute(
                "INSERT INTO decisions (id, workspace_id, brief_id, title, recorded_by) VALUES ('dec-1', ?, ?, 'Hold prices', ?)",
                (ws, saved["id"], user),
            )
            await conn.execute(
                "INSERT INTO evidence_snapshots (id, decision_id, brief_id, source_count, worker_count, brief_content) VALUES ('snap-1', 'dec-1', ?, 0, 0, '{}')",
                (saved["id"],),
            )
            await conn.commit()
            return saved["id"]

    locked_id = asyncio.run(lock_another())
    refused = client.delete(f"/api/briefs/{locked_id}")
    assert refused.status_code == 409, refused.text
    assert client.get(f"/api/briefs/{locked_id}").status_code == 200
    assert client.delete("/api/briefs/missing").status_code == 404
    db.close()
