"""The live run: snapshot, event stream, cancel."""

from __future__ import annotations

from typing import Any, Optional

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from edrak.api.deps import get_current_session, get_db_conn
from edrak.api.run_manager import run_manager
from edrak.api.schemas import RunViewOut, SessionOut
from edrak.api.streaming import format_sse_event
from edrak.db.repositories import analyses as analyses_repo
from edrak.db.repositories import audit as audit_repo

router = APIRouter(prefix="/analyses", tags=["runs"])

SSE_HEADERS = {"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"}


async def _require(db: aiosqlite.Connection, session: SessionOut, analysis_id: str) -> None:
    if not await analyses_repo.get_request(db, analysis_id, session.workspace.workspace_id):
        raise HTTPException(status_code=404, detail="not_found")


@router.get("/{analysis_id}/run", response_model=RunViewOut)
async def get_run_view(
    analysis_id: str,
    request: Request,
    session: SessionOut = Depends(get_current_session),
    db: aiosqlite.Connection = Depends(get_db_conn),
) -> RunViewOut:
    await _require(db, session, analysis_id)
    view = await run_manager.get_run_view(analysis_id, session.workspace.workspace_id)
    if not view:
        raise HTTPException(status_code=404, detail="not_found")
    from edrak.i18n.localize import localize_display, localize_named_titles, ui_language
    from edrak.i18n.phrases import annotate_run

    lang = ui_language(request)
    data = annotate_run(view.model_dump(mode="json"))
    # While agents are running, model-written lines stay English. Translating them calls the
    # same model the workers are using and holds the page on its loading state.
    running = data.get("state") == "running"
    shown = await localize_named_titles(
        db,
        [{"title": data.get("title") or "", "use_case": data.get("use_case") or ""}],
        lang,
        await_model=False,
        schedule=not running,
    )
    data["title"] = shown[0]["title"]
    if not running:
        data = await localize_display(
            db,
            data,
            lang,
            keys={"activity", "text", "message", "verification_activity", "claim", "why_it_matters"},
            await_model=False,
        )
    return RunViewOut.model_validate(data)


@router.get("/{analysis_id}/run/stream")
async def stream_run(
    analysis_id: str,
    session: SessionOut = Depends(get_current_session),
    db: aiosqlite.Connection = Depends(get_db_conn),
):
    await _require(db, session, analysis_id)
    stream = run_manager.get_stream(analysis_id)
    if stream is None or stream.closed:
        view = await run_manager.get_run_view(analysis_id, session.workspace.workspace_id)
        if not view:
            raise HTTPException(status_code=404, detail="not_found")

        async def snapshot():
            yield format_sse_event("complete", {"state": view.state, "brief_id": view.brief_id})

        return StreamingResponse(snapshot(), media_type="text/event-stream", headers=SSE_HEADERS)
    return StreamingResponse(stream.stream(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.post("/{analysis_id}/cancel")
async def cancel_run(
    analysis_id: str,
    session: SessionOut = Depends(get_current_session),
    db: aiosqlite.Connection = Depends(get_db_conn),
) -> dict[str, str]:
    await _require(db, session, analysis_id)
    if not await run_manager.cancel_run(analysis_id):
        raise HTTPException(status_code=409, detail="wrong_state")
    await audit_repo.record(
        db, workspace_id=session.workspace.workspace_id, action="run.cancelled", target_type="run",
        target_id=analysis_id, actor_id=session.user.user_id,
    )
    return {"status": "cancelled", "analysis_id": analysis_id}


class ReviewIn(BaseModel):
    """Checkpoint 2: continue to synthesis, send workers out again, or stop."""

    decision: str
    tasks: list[dict[str, Any]] = Field(default_factory=list)   # [{task_id?, worker, goal, focus}] for replan
    note: Optional[str] = None


@router.post("/{analysis_id}/review")
async def review_run(
    analysis_id: str,
    body: ReviewIn,
    session: SessionOut = Depends(get_current_session),
    db: aiosqlite.Connection = Depends(get_db_conn),
) -> dict[str, str]:
    await _require(db, session, analysis_id)
    try:
        await run_manager.submit_review(
            analysis_id, decision=body.decision, tasks=body.tasks, note=body.note,
            user_id=session.user.user_id, user_name=session.user.name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409 if str(exc) == "no_pending_review" else 422, detail=str(exc))
    await audit_repo.record(
        db, workspace_id=session.workspace.workspace_id, action="run.reviewed", target_type="run",
        target_id=analysis_id, actor_id=session.user.user_id,
        metadata={"decision": body.decision, "tasks": len(body.tasks), "note": body.note},
    )
    return {"status": "resumed", "decision": body.decision}


@router.post("/{analysis_id}/cross-signal/start")
async def start_cross_signal(
    analysis_id: str,
    session: SessionOut = Depends(get_current_session),
    db: aiosqlite.Connection = Depends(get_db_conn),
) -> dict[str, Any]:
    """Run Cross-Signal using this run's verified findings in orchestrator_planning.json."""
    await _require(db, session, analysis_id)
    try:
        result = await run_manager.start_cross_signal_from_planning(analysis_id)
    except ValueError as exc:
        message = str(exc)
        if message in {"not_found", "planning_artifact_not_found"}:
            status_code = 404
        elif message in {
            "verification_routing_trace_not_found",
            "cross_signal_not_selected_by_orchestrator",
        }:
            status_code = 409
        else:
            status_code = 422
        raise HTTPException(status_code=status_code, detail=message) from exc

    await audit_repo.record(
        db,
        workspace_id=session.workspace.workspace_id,
        action="run.cross_signal_started",
        target_type="run",
        target_id=analysis_id,
        actor_id=session.user.user_id,
        metadata={
            "status": result.get("status"),
            "signal_count": len(result.get("signals") or []),
        },
    )
    return result


@router.post("/{analysis_id}/pause")
async def pause_run(
    analysis_id: str,
    session: SessionOut = Depends(get_current_session),
    db: aiosqlite.Connection = Depends(get_db_conn),
) -> dict[str, str]:
    await _require(db, session, analysis_id)
    if not await run_manager.pause_run(analysis_id):
        raise HTTPException(status_code=409, detail="wrong_state")
    return {"status": "pausing"}


@router.post("/{analysis_id}/resume")
async def resume_run(
    analysis_id: str,
    session: SessionOut = Depends(get_current_session),
    db: aiosqlite.Connection = Depends(get_db_conn),
) -> dict[str, str]:
    await _require(db, session, analysis_id)
    try:
        await run_manager.resume_run(analysis_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    return {"status": "resumed"}


@router.post("/{analysis_id}/notify-instead")
async def notify_instead(
    analysis_id: str,
    session: SessionOut = Depends(get_current_session),
    db: aiosqlite.Connection = Depends(get_db_conn),
) -> dict[str, str]:
    """The person leaves the run screen; the bell tells them when the run needs them or is done."""
    await _require(db, session, analysis_id)
    await run_manager.notify_instead(analysis_id)
    return {"status": "ok"}
