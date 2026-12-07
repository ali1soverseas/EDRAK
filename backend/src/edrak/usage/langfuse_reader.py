"""Read traces, generations and scores back from Langfuse's public REST API.

The rest of EDRAK only writes to Langfuse (core/observability.py). This module is the read side,
for the Usage tab. It talks to the REST API directly with httpx instead of the SDK, so it does
not depend on which langfuse package version is installed, and every request is filtered by
``userId = workspace_id`` so a workspace only ever sees its own usage.

Langfuse Cloud removed the v3 read APIs (``/traces``, ``/observations``, ``/sessions``, ``/scores``)
on 2026-11-16. Reads go through ``/api/public/v2/observations`` and ``/api/public/v3/scores``: traces
and sessions are rebuilt by grouping observation rows by ``traceId``. A server without the v2 API
(an older self-hosted Langfuse) answers 404 there, and the reader then falls back to the old routes.

Every endpoint path lives in ``ENDPOINTS``, so they can be adjusted in one place.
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
    "observations_v2": "/api/public/v2/observations",
    "scores_v3": "/api/public/v3/scores",
    # Older servers only (removed from Langfuse Cloud on 2026-11-16).
    "traces": "/api/public/traces",
    "trace": "/api/public/traces/{trace_id}",
    "observations": "/api/public/observations",
    "session": "/api/public/sessions/{session_id}",
    "scores_v1": "/api/public/scores",
}

# Field groups of a v2 observation row the Usage tab reads. ``io`` is added for run detail only.
OBSERVATION_FIELDS = "core,basic,time,usage,model,metadata,prompt,metrics,trace_context"

PAGE_LIMIT = 100          # page size of the old page-numbered APIs (their maximum)
V2_PAGE_LIMIT = 1000      # page size of v2 observations (its maximum)
SCORES_PAGE_LIMIT = 100   # page size of v3 scores (its maximum)
MAX_PAGES = 50            # cap for the old APIs: 5,000 rows per query
MAX_V2_ROWS = 20_000      # cap for v2 observations per query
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

    async def _cursor_paged(
        self, path: str, params: dict[str, Any], *, limit: int, max_rows: int,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Every row of a cursor-paginated listing, up to ``max_rows``. Returns (rows, truncated).

        Raises ``not_found`` when the server has no such route (it answered 404).
        """
        rows: list[dict[str, Any]] = []
        cursor: Optional[str] = None
        while True:
            payload = await self._get(path, {**params, "limit": limit, "cursor": cursor})
            if payload is None and cursor is None:
                raise LangfuseUnavailable("not_found", f"{path} is not available on this Langfuse server")
            if not isinstance(payload, dict):
                return rows, False
            rows.extend(item for item in payload.get("data") or [] if isinstance(item, dict))
            cursor = (payload.get("meta") or {}).get("cursor")
            if not cursor:
                return rows, False
            if len(rows) >= max_rows:
                return rows, True

    # ------------------------------------------------------------------ reads

    async def observations(
        self, workspace_id: str, start: Optional[str] = None, end: Optional[str] = None,
        *, session_id: Optional[str] = None, with_io: bool = False,
    ) -> tuple[list[dict[str, Any]], bool]:
        """The workspace's observations (all types) from v2, by start time and/or session."""
        fields = OBSERVATION_FIELDS + (",io" if with_io else "")
        return await self._cursor_paged(
            ENDPOINTS["observations_v2"],
            {
                "userId": workspace_id, "sessionId": session_id,
                "fromStartTime": start, "toStartTime": end, "fields": fields,
            },
            limit=V2_PAGE_LIMIT, max_rows=MAX_V2_ROWS,
        )

    async def traces(self, workspace_id: str, start: str, end: str) -> tuple[list[dict[str, Any]], bool]:
        """The workspace's traces with activity in [start, end), rebuilt from v2 observations."""
        try:
            rows, truncated = await self.observations(workspace_id, start, end)
        except LangfuseUnavailable as exc:
            if exc.state != "not_found":
                raise
            return await self._legacy_traces(workspace_id, start, end)
        return [_strip(t) for t in traces_from_observations(rows)], truncated

    async def generations(self, workspace_id: str, start: str, end: str) -> tuple[list[dict[str, Any]], bool]:
        """The workspace's LLM calls that started in [start, end)."""
        try:
            rows, truncated = await self.observations(workspace_id, start, end)
        except LangfuseUnavailable as exc:
            if exc.state != "not_found":
                raise
            return await self._paged(
                ENDPOINTS["observations"],
                {"userId": workspace_id, "type": "GENERATION", "fromStartTime": start, "toStartTime": end},
            )
        return [r for r in rows if str(r.get("type", "")).upper() == "GENERATION"], truncated

    async def session_scores(self, session_id: str) -> list[dict[str, Any]]:
        """Scores attached to one session (v3). The session id is already workspace-checked."""
        try:
            rows, _ = await self._cursor_paged(
                ENDPOINTS["scores_v3"], {"sessionId": session_id, "fields": "details,subject"},
                limit=SCORES_PAGE_LIMIT, max_rows=1000,
            )
        except LangfuseUnavailable as exc:
            if exc.state != "not_found":
                raise
            rows, _ = await self._paged(ENDPOINTS["scores_v1"], {"sessionId": session_id})
        return rows

    async def session_traces(self, workspace_id: str, session_id: str) -> list[dict[str, Any]]:
        """Full traces (with observations and scores) of one session that belong to the workspace."""
        try:
            rows, _ = await self.observations(workspace_id, session_id=session_id, with_io=True)
        except LangfuseUnavailable as exc:
            if exc.state != "not_found":
                raise
            return await self._legacy_session_traces(workspace_id, session_id)
        # userId is a server-side filter already; check again so nothing foreign slips through.
        rows = [r for r in rows if r.get("userId") == workspace_id and r.get("sessionId") == session_id]
        traces = traces_from_observations(rows)
        if traces:
            scores = await self.session_scores(session_id)
            for trace in traces:
                trace["scores"] = scores
        return traces

    # ------------------------------------------------------------------ older servers

    async def _legacy_traces(self, workspace_id: str, start: str, end: str) -> tuple[list[dict[str, Any]], bool]:
        return await self._paged(
            ENDPOINTS["traces"],
            {"userId": workspace_id, "fromTimestamp": start, "toTimestamp": end, "orderBy": "timestamp.desc"},
        )

    async def _legacy_session_traces(self, workspace_id: str, session_id: str) -> list[dict[str, Any]]:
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


def _strip(trace: dict[str, Any]) -> dict[str, Any]:
    """A rebuilt trace without its observation rows (the overview does not need them)."""
    return {k: v for k, v in trace.items() if k != "observations"}


def traces_from_observations(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group v2 observation rows by trace into trace dicts shaped like the old ``/traces`` rows.

    Name, tags, user and session come from the rows' trace context; cost is the sum of the rows'
    ``totalCost``; the timestamp is the earliest start and the latency spans first start to last end.
    """
    from edrak.usage.normalize import parse_ts

    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        trace_id = row.get("traceId")
        if trace_id:
            groups.setdefault(str(trace_id), []).append(row)

    traces = []
    for trace_id, items in groups.items():
        root = next((r for r in items if r.get("isRootObservation")), None) or next(
            (r for r in items if not r.get("parentObservationId")), items[0],
        )
        dated = [(parse_ts(r.get("startTime")), r) for r in items]
        dated = [(t, r) for t, r in dated if t]
        starts = [t for t, _ in dated]
        earliest = min(dated, key=lambda pair: pair[0])[1] if dated else None
        ends = [t for t in (parse_ts(r.get("endTime") or r.get("startTime")) for r in items) if t]
        costs = [float(r["totalCost"]) for r in items
                 if isinstance(r.get("totalCost"), (int, float)) and not isinstance(r.get("totalCost"), bool)]
        tags = sorted({t for r in items for t in (r.get("tags") or []) if isinstance(t, str)})
        first = min(starts) if starts else None
        traces.append({
            "id": trace_id,
            "name": root.get("traceName") or next((r.get("traceName") for r in items if r.get("traceName")), "") or "",
            "userId": next((r.get("userId") for r in items if r.get("userId")), None),
            "sessionId": next((r.get("sessionId") for r in items if r.get("sessionId")), None),
            "timestamp": earliest.get("startTime") if earliest else None,
            "tags": tags,
            "totalCost": sum(costs) if costs else None,
            "latency": (max(ends) - first).total_seconds() if first and ends else None,
            "observations": items,
        })
    return traces


reader = LangfuseReader()
