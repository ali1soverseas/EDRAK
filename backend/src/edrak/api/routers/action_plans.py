"""Action plans: draft for a chosen option, edit as new versions, approve to record the decision."""

from __future__ import annotations

import asyncio
import logging
from datetime import date
from typing import Any, Optional

import aiosqlite
from fastapi import Request, APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, ValidationError

from edrak.action_plan.contracts import ActionPlan
from edrak.action_plan.generate import draft_plan
from edrak.action_plan.validate import check, find_cycle, schedule
from edrak.api.deps import get_current_session, get_db_conn
from edrak.api.routers import briefs as briefs_router
from edrak.api.schemas import SessionOut
from edrak.db.connection import get_db
from edrak.db.repositories import action_plans as plans_repo
from edrak.db.repositories import audit as audit_repo
from edrak.db.repositories import briefs as briefs_repo
from edrak.guardrails.plan import check_plan

logger = logging.getLogger(__name__)
router = APIRouter(tags=["action-plans"])
_tasks: set[asyncio.Task] = set()


class CreateIn(BaseModel):
    option_key: str
    note: Optional[str] = Field(default=None, max_length=2000)


class EditIn(BaseModel):
    document: dict[str, Any]
    note: Optional[str] = Field(default=None, max_length=500)


class ApproveIn(BaseModel):
    title: Optional[str] = None
    rationale: Optional[str] = None


async def _brief_doc(db: aiosqlite.Connection, session: SessionOut, brief_id: str) -> dict[str, Any]:
    row = await briefs_repo.get_brief(db, brief_id, session.workspace.workspace_id)
    if not row:
        raise HTTPException(status_code=404, detail="not_found")
    doc = dict(row["document"])
    await briefs_router.merge_live(db, brief_id, doc)
    return doc


def plan_state(row: dict[str, Any]) -> str:
    """draft, edited (a person changed it), approved (locked), or generating / failed / superseded."""
    if row["status"] == "draft" and (row.get("document") or {}).get("edited"):
        return "edited"
    return row["status"]


_COMPARE = {
    "actions": ("title", "description", "owner_role", "validation", "deliverable", "success_measure", "start_week", "duration_weeks", "depends_on"),
    "risks": ("text", "mitigation", "early_warning", "owner_role", "likelihood", "impact"),
    "opportunities": ("text", "how_to_capture"),
}


def mark_origins(new: dict[str, Any], old: dict[str, Any]) -> dict[str, Any]:
    """Items a person added or changed are marked user-edited; untouched ones keep their origin."""
    def items(doc: dict[str, Any], kind: str) -> list[dict[str, Any]]:
        if kind == "actions":
            return [a for w in doc.get("workstreams") or [] for a in w.get("actions") or []]
        return list(doc.get(kind) or [])

    for kind, fields in _COMPARE.items():
        before = {i.get("id"): i for i in items(old, kind)}
        for item in items(new, kind):
            prev = before.get(item.get("id"))
            if prev is None or any(item.get(f) != prev.get(f) for f in fields):
                item["origin"] = "user"
            else:
                item["origin"] = prev.get("origin", "generated")
    new["edited"] = True
    return new


def _present(row: dict[str, Any], versions: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    out = {k: row[k] for k in ("id", "brief_id", "option_key", "version", "status", "note", "error", "created_at", "approved_at", "approved_by")}
    out["state"] = plan_state(row)
    out["document"] = row["document"]
    if row["document"] and row["status"] in ("draft", "approved"):
        try:
            errors, warnings = check(ActionPlan.model_validate(row["document"]))
            out["issues"] = {"errors": errors, "warnings": warnings}
        except ValidationError:
            out["issues"] = {"errors": ["The plan could not be read."], "warnings": []}
    if versions is not None:
        out["versions"] = [{"id": v["id"], "version": v["version"], "status": v["status"], "state": plan_state(v),
                            "created_at": v["created_at"], "note": v["note"], "approved_at": v.get("approved_at")} for v in versions]
    return out


async def _generate(plan_id: str, brief_doc: dict[str, Any], option: dict[str, Any], note: Optional[str]) -> None:
    from edrak.core.llm import set_output_language

    # The plan is written in the brief's language; to_thread carries this context.
    set_output_language(brief_doc.get("language"))
    try:
        plan = await asyncio.to_thread(draft_plan, brief_doc, option, note)
        errors, warnings = check(plan)
        doc = plan.model_dump(mode="json")
        doc["notes"] = [*doc.get("notes", []), *warnings]
        async with get_db() as db:
            await plans_repo.finish(db, plan_id, doc)
            await plans_repo.link_decision(db, plan_id)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Action plan generation failed")
        async with get_db() as db:
            await plans_repo.fail(db, plan_id, f"{type(exc).__name__}: {exc}")


def _spawn(coro: Any) -> None:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


@router.get("/briefs/{brief_id}/action-plans")
async def list_plans(brief_id: str, session: SessionOut = Depends(get_current_session), db: aiosqlite.Connection = Depends(get_db_conn)) -> list[dict[str, Any]]:
    await _brief_doc(db, session, brief_id)
    await plans_repo.expire_stale(db, brief_id)
    rows = await plans_repo.for_brief(db, brief_id)
    keys = sorted({r["option_key"] for r in rows})
    out = []
    for k in keys:
        versions = [r for r in rows if r["option_key"] == k]
        live = next((r for r in reversed(versions) if r["status"] != "superseded"), versions[-1])
        out.append(_present(live, versions))
    return out


@router.post("/briefs/{brief_id}/action-plan")
async def create_plan(brief_id: str, body: CreateIn, session: SessionOut = Depends(get_current_session),
                      db: aiosqlite.Connection = Depends(get_db_conn)) -> dict[str, Any]:
    doc = await _brief_doc(db, session, brief_id)
    option = next((o for o in doc.get("options") or [] if o.get("key") == body.option_key), None)
    if option is None:
        raise HTTPException(status_code=404, detail="option_not_found")
    if body.note:
        verdict = check_plan_text(body.note)
        if verdict:
            raise HTTPException(status_code=422, detail=verdict)
    await plans_repo.expire_stale(db, brief_id)
    current = await plans_repo.current(db, brief_id, body.option_key)
    if current and current["status"] == "approved":
        raise HTTPException(status_code=409, detail="plan_approved_undo_decision_first")
    if current and current["status"] == "generating":
        return {"plan_id": current["id"], "status": "generating"}
    plan_id = await plans_repo.start(db, brief_id=brief_id, workspace_id=session.workspace.workspace_id, option_key=body.option_key,
                                     user_id=session.user.user_id, note=body.note, supersedes=current)
    await audit_repo.record(db, workspace_id=session.workspace.workspace_id, action="action_plan.created", target_type="action_plan",
                            target_id=plan_id, actor_id=session.user.user_id, metadata={"option": body.option_key})
    _spawn(_generate(plan_id, doc, option, body.note))
    return {"plan_id": plan_id, "status": "generating"}


def check_plan_text(text: str) -> Optional[str]:
    from edrak.guardrails.plan import check_free_text

    return check_free_text(text)


@router.get("/action-plans/{plan_id}")
async def get_plan(plan_id: str, request: Request, session: SessionOut = Depends(get_current_session),
                   db: aiosqlite.Connection = Depends(get_db_conn)) -> dict[str, Any]:
    from edrak.i18n.localize import ACTION_KEYS, localize_generated, ui_language

    row = await plans_repo.get(db, plan_id, session.workspace.workspace_id)
    if not row:
        raise HTTPException(status_code=404, detail="not_found")
    if row["status"] == "generating" and await plans_repo.expire_stale(db, row["brief_id"]):
        row = await plans_repo.get(db, plan_id, session.workspace.workspace_id) or row
    versions = [r for r in await plans_repo.for_brief(db, row["brief_id"]) if r["option_key"] == row["option_key"]]
    out = _present(row, versions)
    if isinstance(out.get("document"), dict):
        out["document"] = await localize_generated(db, out["document"], ui_language(request), keys=ACTION_KEYS,
                                                   fill=False, await_model=True)
    return out


@router.put("/action-plans/{plan_id}")
async def edit_plan(plan_id: str, body: EditIn, session: SessionOut = Depends(get_current_session),
                    db: aiosqlite.Connection = Depends(get_db_conn)) -> dict[str, Any]:
    row = await plans_repo.get(db, plan_id, session.workspace.workspace_id)
    if not row:
        raise HTTPException(status_code=404, detail="not_found")
    if row["status"] not in ("draft", "approved"):
        raise HTTPException(status_code=409, detail="only_a_draft_or_approved_plan_can_be_edited")
    # Editing an approved plan never changes it: the edit becomes a new draft version and the approved one stays as history.
    try:
        plan = ActionPlan.model_validate(body.document)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail={"errors": [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:10]]})
    problems = check_plan(plan)
    errors, warnings = check(plan)
    if errors or problems:
        raise HTTPException(status_code=422, detail={"errors": [*errors, *problems], "warnings": warnings})
    plan = schedule(plan)
    prev_doc = row["document"]
    # Baselines come from the stored metrics and are not editable.
    locked = {k["id"]: (k.get("baseline_uid"), k.get("baseline")) for k in prev_doc.get("kpis", [])}
    for k in plan.kpis:
        if k.id in locked:
            k.baseline_uid, k.baseline = locked[k.id]
        before = next((x for x in prev_doc.get("kpis", []) if x.get("id") == k.id), None)
        if before and before.get("target") != k.target:
            k.target_status = "edited"
    document = mark_origins(plan.model_dump(mode="json"), prev_doc)
    new_id = await plans_repo.save_version(db, row, document, session.user.user_id, body.note)
    await plans_repo.link_decision(db, new_id)
    await audit_repo.record(db, workspace_id=session.workspace.workspace_id, action="action_plan.edited", target_type="action_plan",
                            target_id=new_id, actor_id=session.user.user_id)
    saved = await plans_repo.get(db, new_id, session.workspace.workspace_id)
    return _present(saved)  # type: ignore[arg-type]


@router.post("/action-plans/{plan_id}/regenerate")
async def regenerate(plan_id: str, body: CreateIn, session: SessionOut = Depends(get_current_session),
                     db: aiosqlite.Connection = Depends(get_db_conn)) -> dict[str, Any]:
    row = await plans_repo.get(db, plan_id, session.workspace.workspace_id)
    if not row:
        raise HTTPException(status_code=404, detail="not_found")
    return await create_plan(row["brief_id"], CreateIn(option_key=row["option_key"], note=body.note), session, db)


@router.post("/action-plans/{plan_id}/approve")
async def approve_plan(plan_id: str, body: ApproveIn, session: SessionOut = Depends(get_current_session),
                       db: aiosqlite.Connection = Depends(get_db_conn)) -> dict[str, Any]:
    row = await plans_repo.get(db, plan_id, session.workspace.workspace_id)
    if not row:
        raise HTTPException(status_code=404, detail="not_found")
    if row["status"] != "draft":
        raise HTTPException(status_code=409, detail="only_a_draft_can_be_approved")
    plan = ActionPlan.model_validate(row["document"])
    errors, _ = check(plan)
    problems = check_plan(plan)
    if errors or problems:
        raise HTTPException(status_code=422, detail={"errors": [*errors, *problems]})
    steps = [a.title for a in sorted((a for w in plan.workstreams for a in w.actions), key=lambda a: (a.start_week, a.id))][:6]
    review_on: Optional[date] = None
    try:
        review_on = date.fromisoformat(plan.review_date) if plan.review_date else None
    except ValueError:
        review_on = None
    decision = briefs_router.DecisionIn(
        option_label=row["option_key"], title=(body.title or plan.chosen_option.title).strip(),
        rationale=body.rationale or plan.chosen_option.why or plan.objective, review_on=review_on, next_steps=steps)
    # One transaction: the decision, the plan's approval and the earlier approved version's retirement happen together or not at all.
    try:
        # Approving replaces the decision in force, whether it came from an earlier approved plan
        # or was recorded without one. The earlier decision and plan stay in the log as superseded.
        await db.execute("UPDATE decisions SET status = 'superseded' WHERE brief_id = ? AND status = 'decided'", (row["brief_id"],))
        await db.execute("UPDATE action_plans SET status = 'superseded' WHERE brief_id = ? AND status = 'approved' AND id <> ?",
                         (row["brief_id"], plan_id))
        result = await briefs_router.create_decision(
            db, session, row["brief_id"], decision, action_plan_id=plan_id, commit=False,
            user_reason=body.rationale,
        )
        await plans_repo.approve(db, plan_id, session.user.user_id, commit=False)
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    await audit_repo.record(db, workspace_id=session.workspace.workspace_id, action="decision.recorded", target_type="decision",
                            target_id=result["decision_id"], actor_id=session.user.user_id,
                            metadata={"option": row["option_key"], "sources_locked": result["sources_locked"]})
    await audit_repo.record(db, workspace_id=session.workspace.workspace_id, action="action_plan.approved", target_type="action_plan",
                            target_id=plan_id, actor_id=session.user.user_id, metadata={"decision_id": result["decision_id"]})
    return {"plan_id": plan_id, "status": "approved", **result}
