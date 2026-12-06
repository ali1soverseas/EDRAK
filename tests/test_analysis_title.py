"""Analysis names: the model's title when usable, the form's rule otherwise, unique in the workspace."""

import asyncio
from datetime import UTC, datetime

import aiosqlite
from edrak.api import analysis_title
from edrak.api.analysis_service import MAX_TITLE, derive_title
from edrak.api.analysis_title import base_title, choose_title, clean_title, unique_title
from edrak.api.schemas import AnalysisForm
from edrak.contracts import UseCase

DEC = datetime(2026, 12, 7, tzinfo=UTC)


def form(**kw):
    return AnalysisForm(**kw)


def test_market_entry_names_the_customers():
    f = form(use_case=UseCase.MARKET_ENTRY_EXPANSION, market="UAE", target_customers="SME clinics", goal="g")
    assert derive_title(f) == "Expansion into UAE · SME clinics"
    assert derive_title(form(use_case=UseCase.MARKET_ENTRY_EXPANSION, market="UAE", offering="Cloud GPUs")) == "Expansion into UAE · Cloud GPUs"
    assert derive_title(form(use_case=UseCase.MARKET_ENTRY_EXPANSION, market="UAE")) == "Expansion into UAE"


def test_competitive_and_launch_rules():
    f = form(use_case=UseCase.COMPETITIVE_INTELLIGENCE, competitors=["Careem", "Uber", "Bolt"], focus=["pricing"])
    assert derive_title(f) == "Competitors: Careem, Uber +1 · Pricing"
    f = form(use_case=UseCase.PRODUCT_LAUNCH, offering="Premium plan", market="Saudi Arabia")
    assert derive_title(f) == "Launch: Premium plan · Saudi Arabia"
    assert derive_title(form(goal="")) == "Untitled analysis"


def test_long_inputs_are_cut_at_a_word():
    f = form(use_case=UseCase.MARKET_ENTRY_EXPANSION, market="Saudi Arabia",
             target_customers="mid-sized logistics companies running their own regional fleets")
    title = derive_title(f)
    assert len(title) <= MAX_TITLE and title.endswith("…") and "  " not in title
    assert len(derive_title(form(goal="word " * 40))) <= MAX_TITLE


def test_clean_title_accepts_a_neutral_decision_and_rejects_the_rest():
    assert clean_title('"Should we enter the UAE with a low-cost tier?"') == "Should we enter the UAE with a low-cost tier?"
    assert clean_title("Title: respond to Careem's price cuts in Riyadh.") == "Respond to Careem's price cuts in Riyadh"
    assert clean_title("UAE") is None
    assert clean_title("The best way to enter the UAE market") is None
    assert clean_title("word " * 20) is None


def test_base_title_drops_the_uniqueness_suffix():
    assert base_title("Expansion into UAE · Dec 2026 (3)") == "Expansion into UAE"
    assert base_title("Expansion into UAE · SME clinics") == "Expansion into UAE · SME clinics"


async def _db():
    db = await aiosqlite.connect(":memory:")
    db.row_factory = aiosqlite.Row
    await db.execute("CREATE TABLE business_requests (request_id text, workspace_id text, title text)")
    return db


def test_unique_title_adds_the_month_then_a_number():
    async def run():
        db = await _db()
        assert await unique_title(db, "w", "Expansion into UAE", now=DEC) == "Expansion into UAE"
        await db.execute("INSERT INTO business_requests VALUES ('r1', 'w', 'Expansion into UAE')")
        await db.execute("INSERT INTO business_requests VALUES ('r9', 'other', 'Expansion into Qatar')")
        assert await unique_title(db, "w", "Expansion into UAE", now=DEC) == "Expansion into UAE · Dec 2026"
        await db.execute("INSERT INTO business_requests VALUES ('r2', 'w', 'Expansion into UAE · Dec 2026')")
        assert await unique_title(db, "w", "expansion into uae", now=DEC) == "expansion into uae · Dec 2026 (2)"
        # Its own name does not count; another workspace's does not either; % is not a wildcard.
        assert await unique_title(db, "w", "Expansion into UAE", exclude_request_id="r1", now=DEC) == "Expansion into UAE"
        assert await unique_title(db, "w", "Expansion into Qatar", now=DEC) == "Expansion into Qatar"
        assert await unique_title(db, "w", "Expansion%", now=DEC) == "Expansion%"
        await db.close()

    asyncio.run(run())


def test_choose_title_keeps_a_redraft_and_reuses_a_rerun():
    f = form(use_case=UseCase.MARKET_ENTRY_EXPANSION, market="UAE")
    assert choose_title(form=f) == ("Expansion into UAE", True)
    existing = {"request_id": "r1", "title": "Kept name", "form": f.model_dump(mode="json")}
    assert choose_title(form=f, existing=existing) == ("Kept name", False)
    changed = f.model_copy(update={"market": "Qatar"})
    assert choose_title(form=changed, existing=existing) == ("Expansion into Qatar", True)
    assert choose_title(form=f, reuse="Enter the UAE · Nov 2026") == ("Enter the UAE", False)


def test_the_model_name_replaces_the_rule_only_before_the_run(monkeypatch):
    from contextlib import asynccontextmanager

    from edrak.db import connection

    async def run():
        db = await _db()
        await db.execute("ALTER TABLE business_requests ADD COLUMN status text")
        await db.execute("INSERT INTO business_requests VALUES ('r1', 'w', 'Expansion into UAE', 'awaiting_approval')")
        await db.execute("INSERT INTO business_requests VALUES ('r2', 'w', 'Expansion into UAE · Dec 2026', 'running')")
        await db.execute("INSERT INTO business_requests VALUES ('r3', 'w', 'Enter the UAE through a partner', 'completed')")

        @asynccontextmanager
        async def get_db():
            yield db

        async def named(form, company):
            return "Enter the UAE through a partner"

        monkeypatch.setattr(connection, "get_db", get_db)
        monkeypatch.setattr(analysis_title, "model_title", named)
        f = form(use_case=UseCase.MARKET_ENTRY_EXPANSION, market="UAE")
        await analysis_title.rename_from_model("r1", "w", f, "", "Expansion into UAE")
        await analysis_title.rename_from_model("r2", "w", f, "", "Expansion into UAE · Dec 2026")
        rows = {r[0]: r[1] for r in await (await db.execute("SELECT request_id, title FROM business_requests")).fetchall()}
        assert rows["r1"].startswith("Enter the UAE through a partner · ")  # unique: r3 has the plain name
        assert rows["r2"] == "Expansion into UAE · Dec 2026"  # already running: the brief keeps its name
        await db.close()

    asyncio.run(run())


def test_model_title_falls_back_when_the_model_fails(monkeypatch):
    from edrak.core import llm

    def broken(*a, **k):
        raise RuntimeError("no model")

    monkeypatch.setattr(llm, "get_structured", broken)
    assert asyncio.run(analysis_title.model_title(form(goal="g"))) is None
