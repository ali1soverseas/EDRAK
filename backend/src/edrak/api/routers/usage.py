"""The Usage tab: cost, tokens, speed, reliability and quality of the workspace's AI work.

Langfuse data is read live (cached briefly) and joined with EDRAK's own run records. Everything is
scoped to the signed-in workspace. When Langfuse is not connected the endpoints still answer with
what the local database knows, and ``connection.state`` says why the rest is missing.
"""

from __future__ import annotations

from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from edrak.api.deps import get_current_session
from edrak.api.schemas import SessionOut
from edrak.usage.schemas import ConnectionOut, OverviewOut, RunDetailOut, RunsOut
from edrak.usage.service import UsageService, build_service

router = APIRouter(prefix="/usage", tags=["usage"])

Range = Literal["24h", "7d", "30d", "90d"]


def get_usage_service() -> UsageService:
    return build_service()


def _workspace(session: SessionOut, service: UsageService) -> str:
    from edrak.usage.demo import DEMO_WORKSPACE

    return DEMO_WORKSPACE if service.demo else session.workspace.workspace_id


@router.get("/status", response_model=ConnectionOut)
async def usage_status(
    session: SessionOut = Depends(get_current_session),
    service: UsageService = Depends(get_usage_service),
) -> ConnectionOut:
    _status, out = await service.connection()
    return out


@router.get("/overview", response_model=OverviewOut)
async def usage_overview(
    range: Range = Query(default="7d"),
    session: SessionOut = Depends(get_current_session),
    service: UsageService = Depends(get_usage_service),
) -> OverviewOut:
    return await service.overview(_workspace(session, service), range)


@router.get("/runs", response_model=RunsOut)
async def usage_runs(
    range: Range = Query(default="7d"),
    status: Optional[str] = Query(default=None),
    sort: Literal["started", "cost", "duration", "quality", "tokens"] = Query(default="started"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    session: SessionOut = Depends(get_current_session),
    service: UsageService = Depends(get_usage_service),
) -> RunsOut:
    return await service.runs(
        _workspace(session, service), range, status_filter=status, sort=sort, page=page, page_size=page_size,
    )


@router.get("/runs/{request_id}", response_model=RunDetailOut)
async def usage_run_detail(
    request_id: str,
    session: SessionOut = Depends(get_current_session),
    service: UsageService = Depends(get_usage_service),
) -> RunDetailOut:
    detail = await service.run_detail(_workspace(session, service), request_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="not_found")
    return detail
