"""FastAPI dependencies: database connection and the signed-in session."""

from __future__ import annotations

from typing import AsyncGenerator, Optional

import aiosqlite
from fastapi import Cookie, Depends, Header, HTTPException, Request, status

from edrak.api.auth import resolve_session
from edrak.api.schemas import SessionOut, UserOut, WorkspaceOut
from edrak.db.connection import get_db
from edrak.db.repositories.auth import onboarding_state

SESSION_COOKIE = "session_token"


async def get_db_conn() -> AsyncGenerator[aiosqlite.Connection, None]:
    async with get_db() as db:
        yield db


def _token(session_token: Optional[str], authorization: Optional[str]) -> Optional[str]:
    if session_token:
        return session_token
    if authorization:
        parts = authorization.split()
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1]
    return None


# Which product feature an API path belongs to, for grouping LLM usage. First match wins.
_FEATURE_BY_PATH: tuple[tuple[str, str], ...] = (
    ("/api/chat", "chat"),
    ("/api/company/research", "company_research"),
    ("/api/company/facts", "company_research"),
    ("/api/company/profile/import", "profile_import"),
    ("/api/competitor-kb", "competitor_kb"),
    ("/api/entities", "watchlist"),
    ("/api/action-plans", "action_plan"),
    ("/api/briefs", "briefs"),
    ("/api/analyses", "pipeline"),
    ("/api/monitors", "monitors"),
    ("/api/documents", "documents"),
)


def feature_for_path(path: str) -> str:
    for prefix, feature in _FEATURE_BY_PATH:
        if path.startswith(prefix):
            if feature == "briefs" and "/action-plan" in path:
                return "action_plan"
            return feature
    return "other"


def _scope_llm_usage(workspace_id: str, path: str) -> None:
    """Attribute any LLM call made while serving this request to the workspace and feature.

    The values are context variables, so background tasks started from the request inherit them.
    """
    try:
        from edrak.core.observability import set_current_feature, set_current_workspace

        set_current_workspace(workspace_id)
        set_current_feature(feature_for_path(path))
    except Exception:  # noqa: BLE001 - usage attribution must never block a request
        pass


async def get_current_session(
    request: Request,
    session_token: Optional[str] = Cookie(None),
    authorization: Optional[str] = Header(None),
    db: aiosqlite.Connection = Depends(get_db_conn),
) -> SessionOut:
    """The signed-in user and their workspace. 401 when there is no live session."""
    token = _token(session_token, authorization)
    touch_session = request.method.upper() not in {"GET", "HEAD", "OPTIONS"}
    resolved = await resolve_session(db, token, touch=touch_session) if token else None
    if not resolved:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="not_signed_in")
    user, workspace = resolved
    _scope_llm_usage(workspace["workspace_id"], request.url.path)
    onboarding = await onboarding_state(db, workspace["workspace_id"])
    return SessionOut(
        user=UserOut(**user),
        workspace=WorkspaceOut(**workspace),
        onboarding_complete=onboarding["complete"],
        onboarding_step=onboarding["step"],
    )
