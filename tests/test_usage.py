"""The Usage tab: pricing, Langfuse normalisation and reads, the joined service, the DB half and the API."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx
import pytest

from edrak.core.config import settings
from edrak.db import connection
from edrak.usage import pricing
from edrak.usage.langfuse_reader import ConnectionStatus, LangfuseReader, LangfuseUnavailable
from edrak.usage.local import LocalRun
from edrak.usage.normalize import agent_key, attach_sessions, generation_from, preview, trace_from
from edrak.usage.service import UsageService, delta_pct, percentile

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


# --------------------------------------------------------------------------- pricing


@pytest.fixture(autouse=True)
def _fresh_prices(monkeypatch):
    for name in ("LLM_PRICE_INPUT_PER_MILLION", "LLM_PRICE_OUTPUT_PER_MILLION"):
        monkeypatch.delenv(name, raising=False)
    pricing.reload()
    yield
    pricing.reload()


def test_an_unpriced_model_is_unknown_not_free():
    assert pricing.estimate_cost("some-private-model", 1000, 1000) is None


def test_known_model_cost_charges_cached_tokens_at_the_cached_rate():
    # gpt-4o-mini: 0.15 in, 0.60 out, 0.075 cached per million.
    cost = pricing.estimate_cost("gpt-4o-mini", 1_000_000, 1_000_000, cached_input_tokens=400_000)
    assert cost == pytest.approx(0.6 * 0.15 + 0.4 * 0.075 + 0.60)


def test_model_names_match_with_provider_prefix_or_version_suffix():
    assert pricing.price_for("openai/gpt-4o-mini") is not None
    assert pricing.price_for("gpt-4o-mini-2024-07-18") is not None


def test_env_override_prices_an_unlisted_model(monkeypatch):
    monkeypatch.setenv("LLM_PRICE_NVIDIA_NEMOTRON_3_5_SUPER_VL_120B_A12B_INPUT_PER_MILLION", "1")
    monkeypatch.setenv("LLM_PRICE_NVIDIA_NEMOTRON_3_5_SUPER_VL_120B_A12B_OUTPUT_PER_MILLION", "2")
    assert pricing.estimate_cost("nvidia/nemotron-3.5-super-vl-120b-a12b", 1_000_000, 1_000_000) == pytest.approx(3.0)


def test_free_tier_model_costs_zero(monkeypatch):
    monkeypatch.setenv("LLM_PRICE_MY_MODEL_FREE_TIER", "true")
    assert pricing.estimate_cost("my-model", 5000, 5000) == 0.0


# --------------------------------------------------------------------------- normalisation


def _gen(**over: Any) -> dict[str, Any]:
    base = {
        "id": "g1", "traceId": "t1", "type": "GENERATION", "name": "ChatOpenAI",
        "startTime": "2026-12-06T10:00:00.000Z", "endTime": "2026-12-06T10:00:04.000Z",
        "model": "gpt-4o-mini", "usageDetails": {"input": 1000, "output": 200, "total": 1200},
        "calculatedTotalCost": 0.00027, "metadata": {"agent": "competitor_intelligence", "feature": "pipeline"},
    }
    base.update(over)
    return base


def test_generation_uses_langfuse_cost_when_reported():
    g = generation_from(_gen())
    assert (g.cost, g.cost_source) == (0.00027, "langfuse")
    assert g.agent == "competitor"
    assert g.latency_ms == pytest.approx(4000)
    assert (g.input_tokens, g.output_tokens, g.total_tokens) == (1000, 200, 1200)


def test_generation_falls_back_to_estimate_then_unknown():
    estimated = generation_from(_gen(calculatedTotalCost=0, model="gpt-oss:120b"))
    assert estimated.cost_source == "estimated" and estimated.cost > 0
    unknown = generation_from(_gen(calculatedTotalCost=None, model="mystery-llm"))
    assert (unknown.cost, unknown.cost_source) == (None, "unknown")


def test_generation_reads_legacy_usage_fields_and_errors():
    g = generation_from(_gen(usageDetails=None, usage={"input": 7, "output": 3, "total": 10}, level="ERROR",
                             promptName="orchestration/planner", promptVersion=4))
    assert (g.input_tokens, g.output_tokens) == (7, 3)
    assert g.error is True
    assert g.prompt == "orchestration/planner@v4"


def test_agent_names_fold_to_one_key():
    assert agent_key("agent:market_intelligence") == "market"
    assert agent_key("agent-orchestrator") == "orchestrator"
    assert agent_key(None) == "default"


def test_sessions_and_pipeline_feature_come_from_the_trace():
    trace = trace_from({"id": "t1", "name": "edrak-analysis-r1", "sessionId": "r1", "userId": "ws",
                        "tags": ["orchestration", "agent:market"]})
    g = generation_from(_gen(metadata={}))
    attach_sessions([g], [trace])
    assert g.session_id == "r1"
    assert g.feature == "pipeline"
    assert g.agent == "market"


def test_percentile_and_delta():
    assert percentile([1, 2, 3, 4, 5], 50) == 3
    assert percentile([], 95) is None
    assert delta_pct(120, 100) == 20.0
    assert delta_pct(5, 0) is None


# --------------------------------------------------------------------------- reader


@pytest.fixture
def langfuse_on(monkeypatch):
    monkeypatch.setattr(settings, "LANGFUSE_ENABLED", True)
    monkeypatch.setattr(settings, "LANGFUSE_PUBLIC_KEY", "pk")
    monkeypatch.setattr(settings, "LANGFUSE_SECRET_KEY", "sk")
    monkeypatch.setattr(settings, "LANGFUSE_HOST", "http://langfuse.test")


def _reader(handler) -> tuple[LangfuseReader, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    return LangfuseReader(transport=httpx.MockTransport(wrapped)), seen


def test_reader_is_not_configured_without_keys(monkeypatch):
    monkeypatch.setattr(settings, "LANGFUSE_ENABLED", False)
    reader, seen = _reader(lambda r: httpx.Response(200, json={}))
    assert asyncio.run(reader.status()).state == "not_configured"
    with pytest.raises(LangfuseUnavailable):
        asyncio.run(reader.traces("ws", "a", "b"))
    assert seen == []


def test_reader_status_connected_and_auth_failed(langfuse_on):
    ok, _ = _reader(lambda r: httpx.Response(200, json={"data": [{"id": "p1", "name": "EDRAK"}]}))
    status = asyncio.run(ok.status())
    assert (status.state, status.project_id) == ("connected", "p1")
    bad, _ = _reader(lambda r: httpx.Response(401, json={}))
    assert asyncio.run(bad.status()).state == "auth_failed"


def test_reader_unreachable(langfuse_on):
    def boom(request):
        raise httpx.ConnectError("refused")

    reader, _ = _reader(boom)
    assert asyncio.run(reader.status()).state == "unreachable"


def _obs(oid: str, trace: str, *, user: str = "ws-1", session: Optional[str] = None, **over: Any) -> dict[str, Any]:
    """A v2 observation row as Langfuse Cloud returns it."""
    row = {
        "id": oid, "traceId": trace, "type": "GENERATION", "name": "ChatOpenAI",
        "startTime": "2026-12-05T10:00:00.000Z", "endTime": "2026-12-05T10:00:02.000Z",
        "parentObservationId": None, "isRootObservation": True, "level": "DEFAULT",
        "userId": user, "sessionId": session, "traceName": "edrak-analysis-r1", "tags": ["agent:market"],
        "model": "gpt-4o-mini", "usageDetails": {"input": 100, "output": 50, "total": 150},
        "totalCost": 0.002, "totalPrice": "0.000005", "metadata": {"agent": "market", "feature": "pipeline"},
        "latency": 2.0,
    }
    row.update(over)
    return row


def test_reader_scopes_v2_observations_to_the_workspace_and_follows_the_cursor(langfuse_on):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/public/v2/observations"
        cursor = request.url.params.get("cursor")
        if cursor is None:
            return httpx.Response(200, json={"data": [_obs("g1", "t1"), _obs("s1", "t1", type="SPAN")],
                                             "meta": {"cursor": "next"}})
        return httpx.Response(200, json={"data": [_obs("g2", "t2", startTime="2026-12-05T11:00:00.000Z")], "meta": {}})

    reader, seen = _reader(handler)
    gens, truncated = asyncio.run(reader.generations("ws-1", "2026-12-01T00:00:00Z", "2026-12-06T00:00:00Z"))
    assert [g["id"] for g in gens] == ["g1", "g2"] and truncated is False
    assert all(r.url.params["userId"] == "ws-1" for r in seen)
    assert seen[0].url.params["fromStartTime"] == "2026-12-01T00:00:00Z"
    assert "usage" in seen[0].url.params["fields"] and "io" not in seen[0].url.params["fields"]
    assert seen[0].headers["Authorization"].startswith("Basic ")


def test_traces_are_rebuilt_from_observations(langfuse_on):
    rows = [
        _obs("g1", "t1", session="r1", totalCost=0.002),
        _obs("g2", "t1", session="r1", totalCost=0.003, parentObservationId="g1", isRootObservation=False,
             startTime="2026-12-05T10:00:01.000Z", endTime="2026-12-05T10:00:05.000Z", tags=["orchestration"]),
    ]
    reader, _ = _reader(lambda r: httpx.Response(200, json={"data": rows, "meta": {}}))
    traces, _ = asyncio.run(reader.traces("ws-1", "a", "b"))
    assert len(traces) == 1
    trace = traces[0]
    assert (trace["id"], trace["name"], trace["sessionId"], trace["userId"]) == ("t1", "edrak-analysis-r1", "r1", "ws-1")
    assert trace["totalCost"] == pytest.approx(0.005)
    assert trace["latency"] == pytest.approx(5.0)
    assert trace["timestamp"] == "2026-12-05T10:00:00.000Z"
    assert trace["tags"] == ["agent:market", "orchestration"]
    assert "observations" not in trace


def test_v2_total_price_is_a_unit_price_not_the_call_cost():
    gen = generation_from(_obs("g1", "t1", totalCost=None, model="mystery-llm"))
    assert gen.cost is None and gen.cost_source == "unknown"
    assert generation_from(_obs("g1", "t1")).cost == pytest.approx(0.002)


def test_session_traces_attach_v3_scores_and_drop_other_workspaces_rows(langfuse_on):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/public/v3/scores":
            assert request.url.params["sessionId"] == "r1"
            return httpx.Response(200, json={"data": [{"name": "quality_score", "value": 0.8,
                                                       "subject": {"kind": "session", "id": "r1"}}], "meta": {}})
        assert request.url.params["sessionId"] == "r1" and "io" in request.url.params["fields"]
        return httpx.Response(200, json={"data": [
            _obs("g1", "mine", session="r1"), _obs("g2", "theirs", user="ws-2", session="r1"),
        ], "meta": {}})

    reader, _ = _reader(handler)
    traces = asyncio.run(reader.session_traces("ws-1", "r1"))
    assert [t["id"] for t in traces] == ["mine"]
    assert traces[0]["scores"][0]["name"] == "quality_score"
    assert [o["id"] for o in traces[0]["observations"]] == ["g1"]


def test_reader_falls_back_to_the_old_routes_on_a_server_without_v2(langfuse_on):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/v2/" in path or "/v3/" in path:
            return httpx.Response(404)
        page = int(request.url.params["page"])
        rows = [{"id": f"t{page}-{i}"} for i in range(100 if page == 1 else 3)]
        return httpx.Response(200, json={"data": rows, "meta": {"page": page, "totalPages": 2}})

    reader, seen = _reader(handler)
    rows, truncated = asyncio.run(reader.traces("ws-1", "2026-12-01T00:00:00Z", "2026-12-06T00:00:00Z"))
    assert len(rows) == 103 and truncated is False
    assert all(r.url.params["userId"] == "ws-1" for r in seen)
    assert any(r.url.path == "/api/public/traces" for r in seen)


def test_old_server_session_traces_never_return_another_workspaces_trace(langfuse_on):
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/v2/" in path:
            return httpx.Response(404)
        if path.endswith("/sessions/r1"):
            return httpx.Response(200, json={"id": "r1", "traces": [
                {"id": "mine", "userId": "ws-1"}, {"id": "theirs", "userId": "ws-2"},
            ]})
        trace_id = path.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"id": trace_id, "userId": "ws-1" if trace_id == "mine" else "ws-2",
                                         "observations": []})

    reader, _ = _reader(handler)
    traces = asyncio.run(reader.session_traces("ws-1", "r1"))
    assert [t["id"] for t in traces] == ["mine"]


def test_cloud_410_is_reported_as_an_error_not_swallowed(langfuse_on):
    reader, _ = _reader(lambda r: httpx.Response(410, json={"error": "LANGFUSE_V3_API_REMOVED"}))
    with pytest.raises(LangfuseUnavailable) as exc:
        asyncio.run(reader.generations("ws-1", "a", "b"))
    assert exc.value.state == "error"


# --------------------------------------------------------------------------- service


class FakeReader(LangfuseReader):
    def __init__(self, *, connected: bool = True, traces=None, gens=None, sessions=None, fail: bool = False):
        super().__init__()
        self.connected, self._traces, self._gens = connected, traces or [], gens or []
        self._sessions, self.fail = sessions or {}, fail

    async def status(self, *, refresh: bool = False) -> ConnectionStatus:
        if not self.connected:
            return ConnectionStatus("not_configured")
        return ConnectionStatus("connected", host="http://lf", project_id="p1")

    def _check(self):
        if self.fail:
            raise LangfuseUnavailable("unreachable")

    async def traces(self, workspace_id, start, end):
        self._check()
        return [t for t in self._traces if t["userId"] == workspace_id and start <= t["timestamp"] < end], False

    async def generations(self, workspace_id, start, end):
        self._check()
        owners = {t["id"] for t in self._traces if t["userId"] == workspace_id}
        return [g for g in self._gens if g["traceId"] in owners and start <= g["startTime"] < end], False

    async def session_traces(self, workspace_id, session_id):
        self._check()
        return [t for t in self._sessions.get(session_id, []) if t["userId"] == workspace_id]


class FakeLocal:
    def __init__(self, runs: dict[str, list[LocalRun]]):
        self._runs = runs

    async def runs_between(self, workspace_id, start, end):
        lo, hi = datetime.fromisoformat(start.replace("Z", "+00:00")), datetime.fromisoformat(end.replace("Z", "+00:00"))
        return [r for r in self._runs.get(workspace_id, []) if r.started_at and lo <= r.started_at < hi]

    async def run_by_id(self, workspace_id, request_id):
        return next((r for r in self._runs.get(workspace_id, []) if r.request_id == request_id), None)


def _run(rid: str, hours_ago: float, *, status="completed", quality: Optional[float] = 0.8) -> LocalRun:
    start = NOW - timedelta(hours=hours_ago)
    return LocalRun(request_id=rid, title=f"Run {rid}", use_case="competitive_intelligence", launched_by="user",
                    status=status, stage="done", started_at=start, completed_at=start + timedelta(minutes=20),
                    quality=quality, scores={"quality_score": quality} if quality is not None else {})


def _world():
    runs = {"ws-1": [_run("r1", 5), _run("r2", 30), _run("r3", 50, status="failed", quality=None)],
            "ws-2": [_run("x1", 5)]}
    traces, gens = [], []
    for ws, items in runs.items():
        for run in items:
            tid = f"t-{run.request_id}"
            traces.append({"id": tid, "name": f"edrak-analysis-{run.request_id}", "sessionId": run.request_id,
                           "userId": ws, "timestamp": _iso(run.started_at), "tags": ["orchestration"]})
            for i, agent in enumerate(["orchestrator", "market", "market"]):
                gens.append(_gen(id=f"{tid}-{i}", traceId=tid, startTime=_iso(run.started_at + timedelta(minutes=i)),
                                 endTime=_iso(run.started_at + timedelta(minutes=i, seconds=5)),
                                 calculatedTotalCost=0.01 * (3 if run.request_id == "x1" else 1),
                                 metadata={"agent": agent, "feature": "pipeline"}))
    # A chat call that is not part of any run.
    traces.append({"id": "chat1", "name": "agent-default", "sessionId": None, "userId": "ws-1",
                   "timestamp": _iso(NOW - timedelta(hours=2)), "tags": ["agent:default"]})
    gens.append(_gen(id="c1", traceId="chat1", startTime=_iso(NOW - timedelta(hours=2)),
                     calculatedTotalCost=0.005, metadata={"agent": "default", "feature": "chat"}))
    sessions = {r.request_id: [{**t, "observations": [g for g in gens if g["traceId"] == t["id"]], "scores": []}
                               for t in traces if t["sessionId"] == r.request_id]
                for items in runs.values() for r in items}
    return runs, traces, gens, sessions


def _service(**reader_kwargs) -> UsageService:
    runs, traces, gens, sessions = _world()
    reader = FakeReader(traces=traces, gens=gens, sessions=sessions, **reader_kwargs)
    return UsageService(reader, FakeLocal(runs))


def test_overview_joins_langfuse_with_local_runs_for_one_workspace():
    out = asyncio.run(_service().overview("ws-1", "7d", now=NOW))
    assert out.connection.state == "connected"
    assert out.kpis.runs.value == 3
    assert out.kpis.llm_calls.value == 10            # 3 runs x 3 calls + 1 chat call; ws-2's calls excluded
    assert out.kpis.spend.value == pytest.approx(0.095)
    assert out.kpis.cost_per_run.value == pytest.approx(0.03)
    assert out.kpis.success_rate.value == pytest.approx(2 / 3, abs=1e-3)
    assert out.kpis.avg_quality.value == pytest.approx(0.8)
    agents = {r.key: r for r in out.breakdown["agent"]}
    assert agents["market"].calls == 6
    features = {r.key for r in out.breakdown["feature"]}
    assert features == {"pipeline", "chat"}
    assert out.bucket == "day" and len(out.series) >= 7


def test_overview_without_langfuse_keeps_local_numbers_and_leaves_cost_unknown():
    out = asyncio.run(_service(connected=False).overview("ws-1", "7d", now=NOW))
    assert out.connection.state == "not_configured"
    assert out.kpis.runs.value == 3
    assert out.kpis.spend.value is None and out.kpis.tokens.value is None
    assert all(p.cost is None for p in out.series)


def test_overview_degrades_when_langfuse_fails_mid_request():
    out = asyncio.run(_service(fail=True).overview("ws-1", "7d", now=NOW))
    assert out.connection.state == "unreachable"
    assert out.kpis.runs.value == 3 and out.kpis.spend.value is None


def test_runs_sorted_by_cost_and_filtered_by_status():
    service = _service()
    out = asyncio.run(service.runs("ws-1", "7d", sort="cost", now=NOW))
    assert out.total == 3
    assert out.rows[0].llm_calls == 3 and out.rows[0].cost == pytest.approx(0.03)
    failed = asyncio.run(service.runs("ws-1", "7d", status_filter="failed", now=NOW))
    assert [r.request_id for r in failed.rows] == ["r3"]


def test_run_detail_builds_lanes_and_hides_other_workspaces_runs():
    service = _service()
    detail = asyncio.run(service.run_detail("ws-1", "r1"))
    assert detail is not None
    assert {lane.agent for lane in detail.lanes} == {"orchestrator", "market"}
    assert len(detail.generations) == 3
    assert detail.langfuse_url == "http://lf/project/p1/sessions/r1"
    assert any(s.name == "quality_score" and s.source == "edrak" for s in detail.scores)
    assert asyncio.run(service.run_detail("ws-1", "x1")) is None


def test_costly_run_insight_names_the_outlier():
    runs, traces, gens, sessions = _world()
    for g in gens:
        if g["traceId"] == "t-r1":
            g["calculatedTotalCost"] = 0.5
    service = UsageService(FakeReader(traces=traces, gens=gens, sessions=sessions), FakeLocal(runs))
    out = asyncio.run(service.overview("ws-1", "7d", now=NOW))
    costly = next(i for i in out.insights if i.id == "costly_run")
    assert costly.params["request_id"] == "r1"


def test_demo_service_produces_a_full_overview(monkeypatch):
    monkeypatch.setenv("USAGE_DEMO", "1")
    from edrak.usage.demo import DEMO_WORKSPACE
    from edrak.usage.service import build_service

    service = build_service()
    out = asyncio.run(service.overview(DEMO_WORKSPACE, "30d"))
    assert out.connection.demo is True and out.connection.state == "demo"
    assert out.kpis.runs.value and out.kpis.spend.value
    assert out.breakdown["agent"] and out.insights
    first = asyncio.run(service.runs(DEMO_WORKSPACE, "30d")).rows[0]
    detail = asyncio.run(service.run_detail(DEMO_WORKSPACE, first.request_id))
    assert detail is not None and detail.lanes and detail.generations


# --------------------------------------------------------------------------- local database half


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "EDRAK_DB_PATH", tmp_path / "edrak.db")
    connection.reset_ready_cache()
    yield tmp_path / "edrak.db"
    connection.reset_ready_cache()


def _seed(workspace_name: str, started: str, completed: str, status: str = "completed") -> tuple[str, str]:
    from edrak.contracts import (
        BusinessContext, BusinessRequest, CompanyProfile, ResearchPlan, ResearchTask, UseCase, WorkerType,
    )
    from edrak.db.repositories import analyses as analyses_repo
    from edrak.db.repositories import auth as auth_repo
    from edrak.db.repositories import runs as runs_repo

    async def go():
        async with connection.get_db() as db:
            _, ws = await auth_repo.create_account(
                db, email=f"{uuid.uuid4().hex[:6]}@x.com", password_hash="x", full_name="A", job_title=None,
                workspace_name=workspace_name,
            )
            req = BusinessRequest(goal="g", company_profile=CompanyProfile(name="Acme"),
                                  business_context=BusinessContext(use_case=UseCase.COMPETITIVE_INTELLIGENCE))
            await analyses_repo.create_request(
                db, request=req, workspace_id=ws["id"], created_by=ws["owner_id"], title="Gulf payments",
                form={}, competitors=[], markets=[], offering=None, target_customers=None,
                allowed_source_types=["web_search"],
            )
            task = ResearchTask(parent_request_id=req.request_id, worker=WorkerType.COMPETITOR_INTELLIGENCE,
                                goal="g", focus="f", company_profile=req.company_profile,
                                business_context=req.business_context)
            plan = ResearchPlan(request_id=req.request_id, tasks=[task])
            await analyses_repo.save_plan(db, plan)
            await analyses_repo.approve_plan(db, plan.plan_id, user_id=ws["owner_id"])
            await runs_repo.create_run(db, request_id=req.request_id, plan_id=plan.plan_id, triggered_by=ws["owner_id"])
            await db.execute("UPDATE runs SET started_at = ?, completed_at = ?, status = ? WHERE request_id = ?",
                             (started, completed, status, req.request_id))
            await db.execute("INSERT INTO run_evaluations (request_id, metric, value) VALUES (?, 'quality_score', 0.9)",
                             (req.request_id,))
            await db.execute(
                "INSERT INTO run_reviews (request_id, round, status, decision, created_at, decided_at)"
                " VALUES (?, 1, 'resolved', 'continue', '2026-12-05T10:05:00.000Z', '2026-12-05T10:08:00.000Z')",
                (req.request_id,),
            )
            await db.commit()
            return ws["id"], req.request_id

    return asyncio.run(go())


def test_local_runs_are_scoped_and_leave_review_waiting_out_of_the_duration(db_path):
    from edrak.usage.service import DbLocalSource

    ws, request_id = _seed("Mine", "2026-12-05T10:00:00.000Z", "2026-12-05T10:20:00.000Z")
    other_ws, _ = _seed("Theirs", "2026-12-05T11:00:00.000Z", "2026-12-05T11:10:00.000Z")
    source = DbLocalSource()
    runs = asyncio.run(source.runs_between(ws, "2026-12-01T00:00:00.000Z", "2026-12-06T00:00:00.000Z"))
    assert [r.request_id for r in runs] == [request_id]
    run = runs[0]
    assert run.title == "Gulf payments"
    assert run.quality == pytest.approx(0.9)
    assert run.duration_ms == 17 * 60 * 1000  # 20 minutes minus the 3-minute review wait
    assert asyncio.run(source.run_by_id(other_ws, request_id)) is None


# --------------------------------------------------------------------------- API


def test_usage_api_is_signed_in_only_and_serves_demo_data(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from edrak.api.deps import get_current_session
    from edrak.api.routers import usage
    from edrak.api.schemas import SessionOut, UserOut, WorkspaceOut

    monkeypatch.setenv("USAGE_DEMO", "1")
    app = FastAPI()
    app.include_router(usage.router, prefix="/api")
    with TestClient(app) as client:
        assert client.get("/api/usage/overview").status_code == 401

    app.dependency_overrides[get_current_session] = lambda: SessionOut(
        user=UserOut(user_id="u1", email="a@b.c", name="A", title=None),
        workspace=WorkspaceOut(workspace_id="ws-1", name="W"),
        onboarding_complete=True, onboarding_step=5,
    )
    with TestClient(app) as client:
        overview = client.get("/api/usage/overview", params={"range": "30d"})
        assert overview.status_code == 200, overview.text
        body = overview.json()
        assert body["connection"]["demo"] is True and body["kpis"]["spend"]["value"] > 0
        runs = client.get("/api/usage/runs", params={"range": "30d", "sort": "cost"}).json()
        assert runs["rows"]
        detail = client.get(f"/api/usage/runs/{runs['rows'][0]['request_id']}")
        assert detail.status_code == 200 and detail.json()["lanes"]
        assert client.get("/api/usage/runs/missing").status_code == 404
        assert client.get("/api/usage/overview", params={"range": "1y"}).status_code == 422
        assert json.loads(client.get("/api/usage/status").text)["state"] == "demo"


def test_demo_mode_can_come_from_settings_as_well_as_the_environment(monkeypatch):
    from edrak.usage.service import build_service

    monkeypatch.delenv("USAGE_DEMO", raising=False)
    monkeypatch.setattr(settings, "USAGE_DEMO", True)
    assert build_service().demo is True
    monkeypatch.setattr(settings, "USAGE_DEMO", False)
    assert build_service().demo is False


def test_reasoning_tokens_count_as_output():
    # As Langfuse Cloud reported a real nemotron call: the visible output was empty, 20 reasoning tokens.
    usage = {"input": 23, "output": 0, "total": 43, "input_cache_read": 0, "output_reasoning": 20}
    with_totals = generation_from(_obs("g1", "t1", usageDetails=usage, inputUsage=23, outputUsage=20, totalUsage=43))
    assert (with_totals.input_tokens, with_totals.output_tokens, with_totals.total_tokens) == (23, 20, 43)
    details_only = generation_from(_obs("g1", "t1", usageDetails=usage))
    assert (details_only.input_tokens, details_only.output_tokens) == (23, 20)


def test_v2_json_string_io_renders_as_messages():
    assert preview('[{"role": "user", "content": "Reply with ok"}]') == "[user] Reply with ok"
    assert preview('{"role": "assistant", "content": "ok"}') == "ok"
    assert preview("[not json") == "[not json"
