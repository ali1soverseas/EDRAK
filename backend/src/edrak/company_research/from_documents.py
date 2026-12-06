"""Fill what the website left empty from the workspace's uploaded files, straight into the profile and the graph.

The knowledge graph of a workspace starts from the company profile and the approved company facts
(graph_sync.py). When those leave gaps (empty parts of the profile, or important fact categories with no
fact), the files the workspace uploaded are read for them:

* facts: the same extraction and quote check as the website, with the file as the source
  (source tier ``uploaded_document``, address ``internal://<document id>/<file name>``). Only keys no fact
  holds yet are kept, and they are stored as approved, without review, so they reach the graph at once.
  A person can still reject or edit one later, which takes it out of the graph or changes it there.
* the profile: the profile importer's model step on the file's text; only empty fields are filled.

Each file is read once per content (``company_document_reads``). Files a guardrail quarantined, and chunks
it excluded, are never read. Removing a file removes the facts it gave that nobody edited.

The search comes first: files are read only once the company research (the website search) has finished,
or when there is no website to search. A file indexed while a search runs, or before the first search, waits;
the end of the search reads it. Runs when a file finishes indexing and when a company research run ends.
Never raises into either.
Off unless COMPANY_RESEARCH_GRAPH_SYNC and COMPANY_DOCUMENT_FILL are both on.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field, replace
from typing import Any, Optional, Sequence
from urllib.parse import quote, unquote

import aiosqlite

from edrak.agents.customer_trends.utils.text import phrase_pattern, search_key
from edrak.company_profile.draft import build_profile_draft
from edrak.company_profile.extractor import LLMCall, ProfileImportError
from edrak.company_profile.models import ProfileFields, SourceDocument, SourceType
from edrak.company_research.agent.gaps import CATEGORY_KEYWORDS
from edrak.company_research.categories import OTHER, is_category
from edrak.company_research.extraction import SourceDoc
from edrak.company_research.extraction.extract import ExtractionLimits, extract_company_facts
from edrak.company_research.models import DOCUMENT_URL_PREFIX, CompanyFact, FactStatus, NewFact, SourceTier
from edrak.core.config import settings
from edrak.db.connection import get_db
from edrak.db.repositories import company as company_repo
from edrak.db.repositories import company_facts as facts_repo
from edrak.db.repositories import documents as documents_repo
from edrak.db.repositories import fact_keys as keys_repo
from edrak.db.repositories import research_runs as runs_repo
from edrak.db.util import dumps, fetch_all

logger = logging.getLogger(__name__)

# Parts of the profile the importer can fill. Competitors are not among them: the importer does not read them.
PROFILE_FIELDS = ("description", "offerings", "industries", "markets", "target_customer_groups")

_locks: dict[str, asyncio.Lock] = {}


@dataclass
class FillResult:
    skipped_reason: Optional[str] = None
    profile_gaps: list[str] = field(default_factory=list)
    category_gaps: list[str] = field(default_factory=list)
    documents_read: list[str] = field(default_factory=list)
    facts_added: int = 0
    profile_filled: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    synced: bool = False


# ----------------------------------------------------------------------------- addresses


def document_url(document_id: str, name: str) -> str:
    """How a fact cites an uploaded file. Unquoted, it is the address the knowledge base gives the file."""
    return f"{DOCUMENT_URL_PREFIX}{document_id}/{quote(name or 'file', safe='')}"


def document_node_id(source_url: str) -> Optional[str]:
    """The graph's Document id for a fact read from a file (the knowledge base's source_uri), else None."""
    if not source_url.startswith(DOCUMENT_URL_PREFIX):
        return None
    return unquote(source_url)


def document_id_of(source_url: str) -> Optional[str]:
    if not source_url.startswith(DOCUMENT_URL_PREFIX):
        return None
    return source_url[len(DOCUMENT_URL_PREFIX):].split("/", 1)[0] or None


# ----------------------------------------------------------------------------- what is missing


def important_categories() -> tuple[str, ...]:
    names = [n.strip() for n in settings.COMPANY_RESEARCH_IMPORTANT_CATEGORIES.split(",")]
    return tuple(n for n in names if n and is_category(n))


def profile_gaps(company: dict[str, Any]) -> list[str]:
    """The parts of the profile that are empty and that a file could fill."""
    empty = {
        "description": not (company.get("description") or "").strip(),
        "offerings": not company.get("offerings"),
        "industries": not company.get("industries") and not (company.get("industry_other") or "").strip(),
        "markets": not company.get("markets"),
        "target_customer_groups": not company.get("target_customer_groups"),
    }
    return [name for name in PROFILE_FIELDS if empty[name]]


def category_gaps(facts: Sequence[CompanyFact], important: Sequence[str]) -> list[str]:
    """Important categories with no fact a person has not rejected."""
    have = {f.category for f in facts if f.status != FactStatus.REJECTED}
    return [c for c in important if c not in have]


def keep_new_facts(found: Sequence[NewFact], stored: Sequence[CompanyFact]) -> list[NewFact]:
    """What a file adds: facts for keys no fact holds, approved. Of facts the files disagree on, the first."""
    taken = {(f.category, f.key) for f in stored if f.status != FactStatus.REJECTED}
    groups: set[str] = set()
    kept = []
    for fact in found:
        if (fact.category, fact.key) in taken or fact.category == OTHER:
            continue
        if fact.conflict_group:
            if fact.conflict_group in groups:
                continue
            groups.add(fact.conflict_group)
        kept.append(fact.model_copy(update={"status": FactStatus.APPROVED, "run_id": None, "conflict_group": None}))
    return kept


def profile_fields(found: ProfileFields, gaps: Sequence[str]) -> dict[str, Any]:
    """The importer's reading, mapped to the profile's fields, for the empty ones only."""
    values: dict[str, Any] = {
        "description": (found.notes or "").strip(),
        "offerings": list(found.products),
        "industries": [found.industry] if found.industry and found.industry != "other" else [],
        "markets": [{"name": m, "relation": "serves"} for m in found.markets if m.strip()],
        "target_customer_groups": list(found.target_customers),
    }
    return {name: values[name] for name in gaps if values.get(name)}


def _order_by_gaps(docs: list[SourceDoc], gaps: Sequence[str]) -> list[SourceDoc]:
    """Chunks that name a missing category first, so a capped number of model calls reads them."""
    patterns = [phrase_pattern(k) for c in gaps for k in CATEGORY_KEYWORDS.get(c, ())]
    if not patterns:
        return docs

    def hits(doc: SourceDoc) -> int:
        text = search_key(doc.text)
        return sum(1 for p in patterns if p.search(text))

    scored = [(hits(d), i, d) for i, d in enumerate(docs)]
    return [d for _, _, d in sorted(scored, key=lambda s: (-s[0], s[1]))]


# ----------------------------------------------------------------------------- reading files


async def unread_documents(db: aiosqlite.Connection, workspace_id: str) -> list[dict[str, Any]]:
    """Indexed, not quarantined files whose current content has not been read for the company."""
    read = {
        r["document_id"]: r["content_hash"]
        for r in await fetch_all(
            db, "SELECT document_id, content_hash FROM company_document_reads WHERE workspace_id = ?", (workspace_id,)
        )
    }
    out = []
    for doc in await documents_repo.list_documents(db, workspace_id):
        if doc.get("status") != "indexed" or doc.get("guardrail_status") == "quarantined":
            continue
        if doc["id"] in read and read[doc["id"]] == doc.get("content_hash"):
            continue
        out.append(doc)
    return out


async def _texts(db: aiosqlite.Connection, workspace_id: str, docs: Sequence[dict[str, Any]]) -> list[tuple[dict[str, Any], str]]:
    pieces = []
    for doc in docs:
        for chunk in await documents_repo.list_chunks(db, workspace_id, doc["id"]):
            if not chunk["excluded"] and (chunk["content"] or "").strip():
                pieces.append((doc, chunk["content"]))
    return pieces


async def mark_read(
    db: aiosqlite.Connection, workspace_id: str, doc: dict[str, Any], facts_added: int, filled: Sequence[str]
) -> None:
    await db.execute(
        """
        INSERT INTO company_document_reads (workspace_id, document_id, content_hash, facts_added, profile_filled, read_at)
        VALUES (?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%fZ','now'))
        ON CONFLICT (workspace_id, document_id) DO UPDATE SET
          content_hash = excluded.content_hash, facts_added = excluded.facts_added,
          profile_filled = excluded.profile_filled, read_at = excluded.read_at
        """,
        (workspace_id, doc["id"], doc.get("content_hash"), facts_added, dumps(list(filled))),
    )


async def forget_document(db: aiosqlite.Connection, workspace_id: str, document_id: str, *, drop_facts: bool) -> int:
    """Read a file again next time; with `drop_facts`, also remove the facts it gave that nobody edited."""
    await db.execute(
        "DELETE FROM company_document_reads WHERE workspace_id = ? AND document_id = ?", (workspace_id, document_id)
    )
    dropped = 0
    if drop_facts:
        cursor = await db.execute(
            """
            DELETE FROM company_facts
            WHERE workspace_id = ? AND source_tier = ? AND edited_by_user = 0 AND source_url LIKE ?
            """,
            (workspace_id, SourceTier.UPLOADED_DOCUMENT.value, f"{DOCUMENT_URL_PREFIX}{document_id}/%"),
        )
        dropped = cursor.rowcount or 0
    await db.commit()
    return dropped


# ----------------------------------------------------------------------------- the fill


async def search_waiting(db: aiosqlite.Connection, workspace_id: str, company: dict[str, Any]) -> Optional[str]:
    """Why the files must wait for the search, or None once the search is over (or there is nothing to search)."""
    if await runs_repo.active_research_run(db, workspace_id) is not None:
        return "waiting for the company research run to finish"
    if not (company.get("website") or "").strip():
        return None  # no website: the search cannot run, so the files are all there is
    if not await runs_repo.list_research_runs(db, workspace_id, limit=1):
        return "waiting for the company research to run first"
    return None


def enabled() -> bool:
    return bool(settings.COMPANY_RESEARCH_GRAPH_SYNC and settings.COMPANY_DOCUMENT_FILL)


async def fill_from_documents(
    workspace_id: str,
    *,
    fact_llm: Optional[LLMCall] = None,
    profile_llm: Optional[LLMCall] = None,
    limits: Optional[ExtractionLimits] = None,
    conn: Any = None,
) -> FillResult:
    """Read unread files for what the profile and the important categories lack, save it, and sync the graph."""
    if not enabled():
        return FillResult(skipped_reason="filling from files is off (COMPANY_RESEARCH_GRAPH_SYNC, COMPANY_DOCUMENT_FILL)")
    lock = _locks.setdefault(workspace_id, asyncio.Lock())
    async with lock:
        async with get_db() as db:
            return await _fill(db, workspace_id, fact_llm, profile_llm, limits, conn)


async def _fill(
    db: aiosqlite.Connection,
    workspace_id: str,
    fact_llm: Optional[LLMCall],
    profile_llm: Optional[LLMCall],
    limits: Optional[ExtractionLimits],
    conn: Any = None,
) -> FillResult:
    company = await company_repo.get_company(db, workspace_id)
    waiting = await search_waiting(db, workspace_id, company)
    if waiting:
        return FillResult(skipped_reason=waiting)
    stored = await facts_repo.list_facts(db, workspace_id)
    result = FillResult(profile_gaps=profile_gaps(company), category_gaps=category_gaps(stored, important_categories()))
    if not result.profile_gaps and not result.category_gaps:
        result.skipped_reason = "nothing is missing"
        return result
    docs = await unread_documents(db, workspace_id)
    if not docs:
        result.skipped_reason = "no file left to read"
        return result
    pieces = await _texts(db, workspace_id, docs)

    new_facts: list[NewFact] = []
    if result.category_gaps and pieces:
        sources = _order_by_gaps(
            [SourceDoc(url=document_url(d["id"], d["name"]), text=t, tier=SourceTier.UPLOADED_DOCUMENT, title=d["name"]) for d, t in pieces],
            result.category_gaps,
        )
        base = limits or ExtractionLimits.from_settings()
        extraction = await extract_company_facts(
            sources, workspace_id=workspace_id, profile=_profile_of(company), existing=stored,
            keys=await keys_repo.list_fact_keys(db), llm=fact_llm,
            limits=replace(base, max_batches=max(1, settings.COMPANY_DOCUMENT_FILL_MAX_BATCHES)),
        )
        result.warnings += extraction.warnings
        new_facts = keep_new_facts(extraction.facts, stored)

    fields: dict[str, Any] = {}
    if result.profile_gaps and pieces:
        documents = [
            SourceDocument(source_type=SourceType.PDF_PAGE, ref=document_url(d["id"], d["name"]), title=d["name"], text=t)
            for d, t in pieces
        ]
        try:
            draft = await asyncio.to_thread(build_profile_draft, documents, None, llm=profile_llm)
            fields = profile_fields(draft.profile, result.profile_gaps)
        except ProfileImportError as exc:
            result.warnings.append(f"The profile could not be read from the uploaded files: {exc}")

    per_doc: dict[str, int] = {}
    try:
        for fact in new_facts:
            await facts_repo.create_fact(db, fact, commit=False)
            doc_id = document_id_of(fact.source_url) or ""
            per_doc[doc_id] = per_doc.get(doc_id, 0) + 1
        if fields:
            await company_repo.save_company(db, workspace_id, fields, commit=False)
        for doc in docs:
            await mark_read(db, workspace_id, doc, per_doc.get(doc["id"], 0), list(fields))
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    result.documents_read = [d["id"] for d in docs]
    result.facts_added = len(new_facts)
    result.profile_filled = list(fields)

    if new_facts or fields:
        from edrak.company_research.graph_sync import sync_workspace

        sync = await sync_workspace(db, workspace_id, conn=conn)
        result.synced = sync.skipped_reason is None and not sync.error
        if sync.error:
            result.warnings.append(f"The graph was not updated yet: {sync.error}")
    logger.info(
        "Read %d uploaded file(s) for workspace %s: %d fact(s), profile fields %s",
        len(docs), workspace_id, result.facts_added, result.profile_filled or "none",
    )
    return result


def _profile_of(company: dict[str, Any]) -> ProfileFields:
    from edrak.company_research.agent.nodes import profile_of

    return profile_of(company)


async def fill_in_background(workspace_id: str) -> None:
    """For hooks: fill, and log anything that goes wrong instead of raising."""
    if not enabled():
        return
    try:
        await fill_from_documents(workspace_id)
    except Exception:  # noqa: BLE001 - a fill must never break indexing or a research run
        logger.exception("Filling the company from uploaded files failed for workspace %s", workspace_id)


async def remove_document_facts(db: aiosqlite.Connection, workspace_id: str, document_id: str) -> None:
    """When a file is deleted: drop the facts it gave (unless edited) and update the graph. Never raises."""
    try:
        dropped = await forget_document(db, workspace_id, document_id, drop_facts=True)
        if dropped and settings.COMPANY_RESEARCH_GRAPH_SYNC:
            from edrak.company_research.graph_sync import sync_workspace

            await sync_workspace(db, workspace_id)
    except Exception:  # noqa: BLE001
        logger.exception("Removing facts of file %s failed", document_id)
