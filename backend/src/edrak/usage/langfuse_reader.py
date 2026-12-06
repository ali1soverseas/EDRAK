"""Read traces, generations and scores back from Langfuse's public REST API.

The rest of EDRAK only writes to Langfuse (core/observability.py). This module is the read side,
for the Usage tab. It talks to the REST API directly with httpx instead of the SDK, so it does
not depend on which langfuse package version is installed, and every request is filtered by
``userId = workspace_id`` so a workspace only ever sees its own usage.

Every endpoint path lives in ``ENDPOINTS``, so they can be adjusted in one place if the Langfuse
server version answers on different routes.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from dataclasses import dataclass
from typing import Any, Optional

import httpx

from edrak.core.config import settings

logger = logging.getLogger(__name__)

ENDPOINTS = {
    "health": "/api/public/health",
    "projects": "/api/public/projects",
    "traces": "/api/public/traces",
    "trace": "/api/public/traces/{trace_id}",
    "observations": "/api/public/observations",
    "session": "/api/public/sessions/{session_id}",
    "scores_v2": "/api/public/v2/scores",
    "scores_v1": "/api/public/scores",
}

PAGE_LIMIT = 100          # the Langfuse maximum per page
MAX_PAGES = 50            # cap: 5,000 traces or generations per query
CACHE_TTL_S = 60.0
STATUS_TTL_S = 30.0
TIMEOUT_S = 10.0


class LangfuseUnavailable(Exception):
    """Langfuse is not configured, cannot be reached, or rejected the keys."""

    def __init__(self, state: str, detail: str = "") -> None:
        super().__init__(detail or state)
        self.state = state
        self.detail = detail


@dataclass
class ConnectionStatus:
    state: str  # connected | not_configured | unreachable | auth_failed | error
    host: Optional[str] = None
    project_id: Optional[str] = None
    project_name: Optional[str] = None
    detail: str = ""

    @property
    def connected(self) -> bool:
        return self.state == "connected"


def _config() -> tuple[bool, Optional[str], Optional[str], str]:
    from edrak.core.observability import _credentials

    public_key, secret_key, host = _credentials()
    return bool(getattr(settings, "LANGFUSE_ENABLED", False)), public_key, secret_key, host


class LangfuseReader:
    """Async, cached, workspace-scoped reads from one Langfuse project."""

    def __init__(self, transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self._transport = transport
        self._cache: dict[tuple[Any, ...], tuple[float, Any]] = {}
        self._status: Optional[tuple[float, ConnectionStatus]] = None
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ plumbing

    def clear_cache(self) -> None:
        self._cache.clear()
        self._status = None

    def _client(self, host: str, public_key: str, secret_key: str) -> httpx.AsyncClient:
        token = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode("ascii")
        return httpx.AsyncClient(
            base_url=host,
            headers={"Authorization": f"Basic {token}", "Accept": "application/json"},
            timeout=TIMEOUT_S,
            transport=self._transport,
        )

    async def _get(self, path: str, params: Optional[dict[str, Any]] = None) -> Any:
        enabled, public_key, secret_key, host = _config()
        if not enabled or not public_key or not secret_key:
            raise LangfuseUnavailable("not_configured")
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        key = (host, public_key, path, tuple(sorted((k, str(v)) for k, v in clean.items())))
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_TTL_S:
            return hit[1]
        try:
            async with self._client(host, public_key, secret_key) as client:
                response = await client.get(path, params=clean)
        except httpx.HTTPError as exc:
            raise LangfuseUnavailable("unreachable", type(exc).__name__) from exc
        if response.status_code in (401, 403):
            raise LangfuseUnavailable("auth_failed", f"HTTP {response.status_code}")
        if response.status_code == 404:
            return None
        if response.status_code >= 400:
            raise LangfuseUnavailable("error", f"HTTP {response.status_code} on {path}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise LangfuseUnavailable("error", f"invalid JSON from {path}") from exc
        self._cache[key] = (time.monotonic(), payload)
        return payload

    async def _paged(self, path: str, params: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
        """Every row of a paginated listing, up to MAX_PAGES. Returns (rows, truncated)."""
        rows: list[dict[str, Any]] = []
        page = 1
        while page <= MAX_PAGES:
            payload = await self._get(path, {**params, "page": page, "limit": PAGE_LIMIT})
            if payload is None and page == 1:
                raise LangfuseUnavailable("not_found", f"{path} is not available on this Langfuse server")
            if not isinstance(payload, dict):
                break
            data = payload.get("data") or []
            rows.extend(item for item in data if isinstance(item, dict))
            meta = payload.get("meta") or {}
            total_pages = meta.get("totalPages")
            if not data or len(data) < PAGE_LIMIT or (isinstance(total_pages, int) and page >= total_pages):
                return rows, False
            page += 1
        return rows, True

    # ------------------------------------------------------------------ status

    async def status(self, *, refresh: bool = False) -> ConnectionStatus:
        """Whether Langfuse is configured and answering, checked at most every 30 s."""
        if not refresh and self._status and time.monotonic() - self._status[0] < STATUS_TTL_S:
            return self._status[1]
        async with self._lock:
            enabled, public_key, secret_key, host = _config()
            if not enabled or not public_key or not secret_key:
                status = ConnectionStatus("not_configured", host=host if enabled else None)
            else:
                status = await self._probe(host, public_key, secret_key)
            self._status = (time.monotonic(), status)
            return status

    async def _probe(self, host: str, public_key: str, secret_key: str) -> ConnectionStatus:
        try:
            async with self._client(host, public_key, secret_key) as client:
                response = await client.get(ENDPOINTS["projects"])
        except httpx.HTTPError as exc:
            return ConnectionStatus("unreachable", host=host, detail=type(exc).__name__)
        if response.status_code in (401, 403):
            return ConnectionStatus("auth_failed", host=host, detail=f"HTTP {response.status_code}")
        if response.status_code != 200:
            return ConnectionStatus("error", host=host, detail=f"HTTP {response.status_code}")
        try:
            data = (response.json() or {}).get("data") or []
        except ValueError:
            data = []
        project = data[0] if data and isinstance(data[0], dict) else {}
        return ConnectionStatus(
            "connected", host=host, project_id=project.get("id"), project_name=project.get("name"),
        )

    async def require(self) -> ConnectionStatus:
        status = await self.status()
        if not status.connected:
            raise LangfuseUnavailable(status.state, status.detail)
        return status

    # ------------------------------------------------------------------ reads

    async def traces(self, workspace_id: str, start: str, end: str) -> tuple[list[dict[str, Any]], bool]:
        """The workspace's traces that started in [start, end)."""
        return await self._paged(
            ENDPOINTS["traces"],
            {"userId": workspace_id, "fromTimestamp": start, "toTimestamp": end, "orderBy": "timestamp.desc"},
        )

    async def generations(self, workspace_id: str, start: str, end: str) -> tuple[list[dict[str, Any]], bool]:
        """The workspace's LLM calls that started in [start, end)."""
        return await self._paged(
            ENDPOINTS["observations"],
            {"userId": workspace_id, "type": "GENERATION", "fromStartTime": start, "toStartTime": end},
        )

    async def scores(self, workspace_id: str, start: str, end: str) -> list[dict[str, Any]]:
        params = {"userId": workspace_id, "fromTimestamp": start, "toTimestamp": end}
        try:
            rows, _ = await self._paged(ENDPOINTS["scores_v2"], params)
            return rows
        except LangfuseUnavailable as exc:
            if exc.state not in ("error", "not_found"):
                raise
        rows, _ = await self._paged(ENDPOINTS["scores_v1"], params)
        return rows

    async def session_traces(self, workspace_id: str, session_id: str) -> list[dict[str, Any]]:
        """Full traces (with observations and scores) of one session that belong to the workspace."""
        session = await self._get(ENDPOINTS["session"].format(session_id=session_id))
        listed = (session or {}).get("traces") or []
        if not listed:
            rows, _ = await self._paged(ENDPOINTS["traces"], {"userId": workspace_id, "sessionId": session_id})
            listed = rows
        full: list[dict[str, Any]] = []
        for trace in listed:
            if not isinstance(trace, dict) or trace.get("userId") not in (workspace_id, None):
                continue
            detail = await self._get(ENDPOINTS["trace"].format(trace_id=trace.get("id")))
            if isinstance(detail, dict) and detail.get("userId") == workspace_id:
                full.append(detail)
        return full


reader = LangfuseReader()
