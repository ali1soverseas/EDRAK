"""The Usage tab's numbers: Langfuse's LLM telemetry joined with EDRAK's own run records.

Langfuse knows what every LLM call cost, how long it took and which agent made it. EDRAK's database
knows what each run was for, how it ended, how long it really took and how good the brief was.
Neither alone answers "what did this analysis cost and was it worth it", so this module joins them
on the run id (the Langfuse session id) and turns the result into KPIs, breakdowns and insights.

When Langfuse is not connected, everything Langfuse-only is ``None`` (never 0) and the local half
still answers.
"""

from __future__ import annotations

import logging
import os
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Optional, Protocol

from edrak.usage.langfuse_reader import ConnectionStatus, LangfuseReader, LangfuseUnavailable
from edrak.usage.local import FINISHED, LocalRun
from edrak.usage.normalize import (
    GRAPH_STEPS,
    Generation,
    Trace,
    agent_key,
    attach_sessions,
    generation_from,
    iso,
    parse_ts,
    trace_from,
)
from edrak.usage.schemas import (
    BreakdownRow,
    ConnectionOut,
    CostCoverage,
    Insight,
    Kpi,
    KpisOut,
    Lane,
    LaneSegment,
    OverviewOut,
    QualityOut,
    QualityPoint,
    RunDetailOut,
    RunGeneration,
    RunRow,
    RunScore,
    RunsOut,
    RunTrace,
    SeriesPoint,
    StepSpan,
)

logger = logging.getLogger(__name__)

RANGES: dict[str, timedelta] = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "90d": timedelta(days=90),
}
MAX_INSIGHTS = 5
MAX_STEPS = 80


class LocalSource(Protocol):
    async def runs_between(self, workspace_id: str, start: str, end: str) -> list[LocalRun]: ...
    async def run_by_id(self, workspace_id: str, request_id: str) -> Optional[LocalRun]: ...


class DbLocalSource:
    """LocalSource over the real SQLite database."""

    async def runs_between(self, workspace_id: str, start: str, end: str) -> list[LocalRun]:
        from edrak.db.connection import get_db
        from edrak.usage import local

        async with get_db() as db:
            return await local.runs_between(db, workspace_id, start, end)

    async def run_by_id(self, workspace_id: str, request_id: str) -> Optional[LocalRun]:
        from edrak.db.connection import get_db
        from edrak.usage import local

        async with get_db() as db:
            return await local.run_by_id(db, workspace_id, request_id)


# --------------------------------------------------------------------------- small maths


def percentile(values: Iterable[float], pct: float) -> Optional[float]:
    data = sorted(v for v in values if v is not None)
    if not data:
        return None
    if len(data) == 1:
        return round(data[0], 1)
    rank = (len(data) - 1) * pct / 100
    low, high = int(rank), min(int(rank) + 1, len(data) - 1)
    return round(data[low] + (data[high] - data[low]) * (rank - low), 1)


def delta_pct(current: Optional[float], previous: Optional[float]) -> Optional[float]:
    if current is None or previous is None or previous == 0:
        return None
    return round((current - previous) / abs(previous) * 100, 1)


def _mean(values: Iterable[Optional[float]]) -> Optional[float]:
    data = [v for v in values if v is not None]
    return statistics.fmean(data) if data else None


def _sum_cost(gens: Iterable[Generation]) -> Optional[float]:
    known = [g.cost for g in gens if g.cost is not None]
    return round(sum(known), 6) if known else None


def _kpi(current: Optional[float], previous: Optional[float], *, estimated: bool = False) -> Kpi:
    return Kpi(value=current, previous=previous, delta_pct=delta_pct(current, previous), estimated=estimated)


# --------------------------------------------------------------------------- snapshot


@dataclass
class Snapshot:
    """Everything one workspace did in one window: local runs plus (when connected) Langfuse data."""

    start: datetime
    end: datetime
    runs: list[LocalRun]
    traces: list[Trace]
    generations: list[Generation]
    connected: bool
    truncated: bool = False

    @property
    def run_ids(self) -> set[str]:
        return {r.request_id for r in self.runs}

    def by_session(self) -> dict[str, list[Generation]]:
        out: dict[str, list[Generation]] = defaultdict(list)
        for gen in self.generations:
            if gen.session_id:
                out[gen.session_id].append(gen)
        return out


def _bucket_floor(value: datetime, bucket: str) -> datetime:
    if bucket == "hour":
        return value.replace(minute=0, second=0, microsecond=0)
    return value.replace(hour=0, minute=0, second=0, microsecond=0)


def _breakdown(gens: list[Generation], key: Callable[[Generation], Optional[str]]) -> list[BreakdownRow]:
    groups: dict[str, list[Generation]] = defaultdict(list)
    for gen in gens:
        name = key(gen)
        if name:
            groups[name].append(gen)
    total_cost = _sum_cost(gens) or 0.0
    rows = []
    for name, items in groups.items():
        cost = _sum_cost(items)
        rows.append(BreakdownRow(
            key=name,
            cost=cost,
            cost_estimated=any(g.cost_source == "estimated" for g in items),
            tokens_in=sum(g.input_tokens for g in items),
            tokens_out=sum(g.output_tokens for g in items),
            calls=len(items),
            errors=sum(1 for g in items if g.error),
            p50_ms=percentile((g.latency_ms for g in items if g.latency_ms is not None), 50),
            p95_ms=percentile((g.latency_ms for g in items if g.latency_ms is not None), 95),
            share=round(cost / total_cost, 4) if cost is not None and total_cost > 0 else None,
        ))
    rows.sort(key=lambda r: (r.cost or 0, r.calls), reverse=True)
    return rows


def _feature(gen: Generation) -> str:
    return gen.feature or "other"


# --------------------------------------------------------------------------- service


class UsageService:
    def __init__(self, reader: LangfuseReader, local: LocalSource, *, demo: bool = False) -> None:
        self.reader = reader
        self.local = local
        self.demo = demo

    # ---------------------------------------------------------------- connection

    def _ui_base(self, status: ConnectionStatus) -> Optional[str]:
        from edrak.core.config import settings

        base = os.getenv("LANGFUSE_UI_URL") or getattr(settings, "LANGFUSE_UI_URL", None) or status.host
        return base.rstrip("/") if base else None

    def _session_url(self, status: ConnectionStatus, session_id: str) -> Optional[str]:
        base = self._ui_base(status)
        if not base or not status.project_id:
            return None
        return f"{base}/project/{status.project_id}/sessions/{session_id}"

    def _trace_url(self, status: ConnectionStatus, trace_id: str, html_path: Optional[str]) -> Optional[str]:
        base = self._ui_base(status)
        if not base:
            return None
        if html_path:
            return f"{base}{html_path}"
        if status.project_id:
            return f"{base}/project/{status.project_id}/traces/{trace_id}"
        return None

    async def connection(self) -> tuple[ConnectionStatus, ConnectionOut]:
        status = await self.reader.status()
        base = self._ui_base(status) if status.connected else None
        out = ConnectionOut(
            state="demo" if self.demo else status.state,  # type: ignore[arg-type]
            host=status.host,
            project_name=status.project_name,
            detail=status.detail,
            demo=self.demo,
            langfuse_url=f"{base}/project/{status.project_id}" if base and status.project_id else base,
        )
        return status, out

    # ---------------------------------------------------------------- snapshot

    async def snapshot(self, workspace_id: str, start: datetime, end: datetime, status: ConnectionStatus) -> Snapshot:
        start_s, end_s = iso(start), iso(end)
        runs = await self.local.runs_between(workspace_id, start_s, end_s)
        traces: list[Trace] = []
        gens: list[Generation] = []
        truncated = False
        connected = status.connected
        if connected:
            try:
                raw_traces, cut_t = await self.reader.traces(workspace_id, start_s, end_s)
                raw_gens, cut_g = await self.reader.generations(workspace_id, start_s, end_s)
                traces = [trace_from(t) for t in raw_traces]
                gens = [generation_from(g) for g in raw_gens]
                attach_sessions(gens, traces)
                truncated = cut_t or cut_g
            except LangfuseUnavailable as exc:
                logger.warning("Usage: Langfuse read failed (%s %s); showing local data only", exc.state, exc.detail)
                connected = False
        return Snapshot(start, end, runs, traces, gens, connected, truncated)

    # ---------------------------------------------------------------- overview

    def _kpis(self, cur: Snapshot, prev: Snapshot) -> KpisOut:
        def langfuse(fn: Callable[[Snapshot], Optional[float]]) -> tuple[Optional[float], Optional[float]]:
            return (fn(cur) if cur.connected else None, fn(prev) if prev.connected else None)

        def cost_per_run(s: Snapshot) -> Optional[float]:
            sessions = s.by_session()
            costs = [_sum_cost(sessions[r.request_id]) for r in s.runs if sessions.get(r.request_id)]
            costs = [c for c in costs if c is not None]
            return round(statistics.fmean(costs), 6) if costs else None

        def success(s: Snapshot) -> Optional[float]:
            finished = [r for r in s.runs if r.status in FINISHED]
            if not finished:
                return None
            return round(sum(1 for r in finished if r.status in ("completed", "partial")) / len(finished), 4)

        def error_rate(s: Snapshot) -> Optional[float]:
            return round(sum(1 for g in s.generations if g.error) / len(s.generations), 4) if s.generations else None

        estimated = any(g.cost_source == "estimated" for g in cur.generations)
        spend = langfuse(lambda s: _sum_cost(s.generations))
        tokens = langfuse(lambda s: float(sum(g.total_tokens for g in s.generations)))
        calls = langfuse(lambda s: float(len(s.generations)))
        cpr = langfuse(cost_per_run)
        err = langfuse(error_rate)
        p95 = langfuse(lambda s: percentile((g.latency_ms for g in s.generations if g.latency_ms is not None), 95))
        return KpisOut(
            spend=_kpi(*spend, estimated=estimated),
            runs=_kpi(float(len(cur.runs)), float(len(prev.runs))),
            cost_per_run=_kpi(*cpr, estimated=estimated),
            tokens=_kpi(*tokens),
            llm_calls=_kpi(*calls),
            avg_duration_ms=_kpi(
                _mean(r.duration_ms for r in cur.runs if r.status in FINISHED),
                _mean(r.duration_ms for r in prev.runs if r.status in FINISHED),
            ),
            success_rate=_kpi(success(cur), success(prev)),
            avg_quality=_kpi(_mean(r.quality for r in cur.runs), _mean(r.quality for r in prev.runs)),
            error_rate=_kpi(*err),
            p95_latency_ms=_kpi(*p95),
        )

    def _series(self, snap: Snapshot, bucket: str) -> list[SeriesPoint]:
        step = timedelta(hours=1) if bucket == "hour" else timedelta(days=1)
        cursor = _bucket_floor(snap.start, bucket)
        points: dict[datetime, dict[str, Any]] = {}
        while cursor <= snap.end:
            points[cursor] = {"cost": None, "tokens": 0, "calls": 0, "errors": 0, "runs": 0}
            cursor += step
        for gen in snap.generations:
            if not gen.start:
                continue
            slot = points.get(_bucket_floor(gen.start, bucket))
            if slot is None:
                continue
            if gen.cost is not None:
                slot["cost"] = (slot["cost"] or 0.0) + gen.cost
            slot["tokens"] += gen.total_tokens
            slot["calls"] += 1
            slot["errors"] += 1 if gen.error else 0
        for run in snap.runs:
            if run.started_at:
                slot = points.get(_bucket_floor(run.started_at, bucket))
                if slot is not None:
                    slot["runs"] += 1
        out = []
        for t, v in points.items():
            if snap.connected:
                out.append(SeriesPoint(
                    t=iso(t), cost=round(v["cost"], 6) if v["cost"] is not None else 0.0,
                    tokens=v["tokens"], calls=v["calls"], errors=v["errors"], runs=v["runs"],
                ))
            else:
                out.append(SeriesPoint(t=iso(t), runs=v["runs"]))
        return out

    def _quality(self, snap: Snapshot, bucket: str) -> QualityOut:
        sessions = snap.by_session()
        metric_values: dict[str, list[float]] = defaultdict(list)
        points = []
        buckets: dict[datetime, list[float]] = defaultdict(list)
        for run in snap.runs:
            for name, value in run.scores.items():
                metric_values[name].append(value)
            if run.quality is None:
                continue
            points.append(QualityPoint(
                request_id=run.request_id, title=run.title, quality=round(run.quality, 3),
                cost=_sum_cost(sessions.get(run.request_id, [])) if snap.connected else None,
                started_at=iso(run.started_at),
            ))
            if run.started_at:
                buckets[_bucket_floor(run.started_at, bucket)].append(run.quality)
        return QualityOut(
            metrics={k: round(statistics.fmean(v), 3) for k, v in sorted(metric_values.items())},
            points=points,
            series=[{"t": iso(t), "quality": round(statistics.fmean(v), 3)} for t, v in sorted(buckets.items())],
        )

    def _coverage(self, snap: Snapshot) -> CostCoverage:
        unpriced = sorted({g.model for g in snap.generations if g.cost_source == "unknown"})
        return CostCoverage(
            langfuse=sum(1 for g in snap.generations if g.cost_source == "langfuse"),
            estimated=sum(1 for g in snap.generations if g.cost_source == "estimated"),
            unknown=sum(1 for g in snap.generations if g.cost_source == "unknown"),
            unpriced_models=unpriced,
        )

    def _insights(self, cur: Snapshot, prev: Snapshot, kpis: KpisOut, by_agent: list[BreakdownRow]) -> list[Insight]:
        found: list[Insight] = []
        if cur.connected and cur.generations:
            spend = kpis.spend

            def priced_share(snap: Snapshot) -> float:
                gens = snap.generations
                return sum(1 for g in gens if g.cost_source != "unknown") / len(gens) if gens else 0.0

            # A swing in spend only means something when both periods are (nearly) fully priced.
            comparable = priced_share(cur) >= 0.9 and priced_share(prev) >= 0.9
            if comparable and spend.delta_pct is not None and abs(spend.delta_pct) >= 15:
                found.append(Insight(
                    id="spend_change", tone="warning" if spend.delta_pct > 0 else "positive",
                    params={"pct": spend.delta_pct},
                ))
            top = by_agent[0] if by_agent else None
            if top and top.share and top.share >= 0.25:
                prev_rows = _breakdown(prev.generations, lambda g: g.agent) if prev.connected else []
                prev_share = next((r.share for r in prev_rows if r.key == top.key), None)
                found.append(Insight(id="top_agent", params={"agent": top.key, "share": top.share, "prev_share": prev_share}))

            sessions = cur.by_session()
            run_costs = [
                (run, c) for run in cur.runs
                if (c := _sum_cost(sessions.get(run.request_id, []))) is not None and c > 0
            ]
            if len(run_costs) >= 3:
                median = statistics.median(c for _, c in run_costs)
                run, cost = max(run_costs, key=lambda rc: rc[1])
                if median > 0 and cost >= 2 * median:
                    found.append(Insight(
                        id="costly_run", tone="warning",
                        params={"request_id": run.request_id, "title": run.title, "multiple": round(cost / median, 1)},
                    ))

            err = kpis.error_rate.value
            if err is not None and err >= 0.05 and len(cur.generations) >= 10:
                worst = max(by_agent, key=lambda r: r.errors) if by_agent else None
                found.append(Insight(
                    id="errors", tone="warning",
                    params={"rate": err, "agent": worst.key if worst and worst.errors else None},
                ))

            unpriced = self._coverage(cur).unpriced_models
            if unpriced:
                found.append(Insight(id="unpriced", tone="warning", params={"models": unpriced[:3]}))

            background = [g for g in cur.generations if (g.feature or "other") != "pipeline"]
            total = _sum_cost(cur.generations) or 0
            bg_cost = _sum_cost(background) or 0
            if total > 0 and bg_cost / total >= 0.1:
                features = _breakdown(background, _feature)
                found.append(Insight(
                    id="background_share",
                    params={"share": round(bg_cost / total, 4), "feature": features[0].key if features else None},
                ))

            slow = max((r for r in by_agent if r.p95_ms), key=lambda r: r.p95_ms or 0, default=None)
            if slow and slow.p95_ms and slow.p95_ms >= 30_000:
                found.append(Insight(id="slow_agent", params={"agent": slow.key, "p95_ms": slow.p95_ms}))

        quality, cpr = kpis.avg_quality, kpis.cost_per_run
        if quality.value is not None and quality.previous is not None and cpr.delta_pct is not None:
            tone = "positive" if (quality.value >= quality.previous - 0.02 and cpr.delta_pct <= 0) else "neutral"
            found.append(Insight(
                id="quality_cost", tone=tone,
                params={"quality": round(quality.value, 3), "quality_prev": round(quality.previous, 3), "cost_pct": cpr.delta_pct},
            ))
        elif quality.value is not None:
            found.append(Insight(id="quality", params={"quality": round(quality.value, 3)}))

        failed = sum(1 for r in cur.runs if r.status == "failed")
        if failed:
            found.append(Insight(id="failed_runs", tone="warning", params={"count": failed, "total": len(cur.runs)}))

        runs = kpis.runs
        if not cur.connected and runs.delta_pct is not None and abs(runs.delta_pct) >= 20:
            found.append(Insight(id="runs_change", params={"pct": runs.delta_pct}))
        if not cur.runs and not cur.generations:
            found.append(Insight(id="no_activity"))
        return found[:MAX_INSIGHTS]

    async def overview(self, workspace_id: str, range_key: str, now: Optional[datetime] = None) -> OverviewOut:
        status, connection = await self.connection()
        end = now or datetime.now(timezone.utc)
        span = RANGES[range_key]
        start = end - span
        bucket = "hour" if range_key == "24h" else "day"
        cur = await self.snapshot(workspace_id, start, end, status)
        prev = await self.snapshot(workspace_id, start - span, start, status)
        if status.connected and not cur.connected:
            connection.state = "unreachable"
        kpis = self._kpis(cur, prev)
        by_agent = _breakdown(cur.generations, lambda g: g.agent)
        return OverviewOut(
            connection=connection,
            range=range_key,  # type: ignore[arg-type]
            start=iso(start),
            end=iso(end),
            bucket=bucket,  # type: ignore[arg-type]
            kpis=kpis,
            series=self._series(cur, bucket),
            insights=self._insights(cur, prev, kpis, by_agent),
            breakdown={
                "agent": by_agent,
                "model": _breakdown(cur.generations, lambda g: g.model),
                "feature": _breakdown(cur.generations, _feature),
                "prompt": _breakdown(cur.generations, lambda g: g.prompt),
            },
            quality=self._quality(cur, bucket),
            cost_coverage=self._coverage(cur),
            truncated=cur.truncated,
        )

    # ---------------------------------------------------------------- runs

    @staticmethod
    def _run_row(run: LocalRun, gens: Optional[list[Generation]]) -> RunRow:
        row = RunRow(
            request_id=run.request_id, title=run.title, use_case=run.use_case, launched_by=run.launched_by,
            status=run.status, stage=run.stage, started_at=iso(run.started_at), duration_ms=run.duration_ms,
            quality=round(run.quality, 3) if run.quality is not None else None, brief_id=run.brief_id,
            agents=sorted(agent_key(w) for w in run.workers),
        )
        if gens is not None:
            row.cost = _sum_cost(gens)
            row.cost_estimated = any(g.cost_source == "estimated" for g in gens)
            row.tokens = sum(g.total_tokens for g in gens)
            row.llm_calls = len(gens)
            row.errors = sum(1 for g in gens if g.error)
            seen = {g.agent for g in gens if g.agent != "default"}
            row.agents = sorted(set(row.agents) | seen)
        return row

    async def runs(
        self, workspace_id: str, range_key: str, *, status_filter: Optional[str] = None,
        sort: str = "started", page: int = 1, page_size: int = 25, now: Optional[datetime] = None,
    ) -> RunsOut:
        status, connection = await self.connection()
        end = now or datetime.now(timezone.utc)
        snap = await self.snapshot(workspace_id, end - RANGES[range_key], end, status)
        if status.connected and not snap.connected:
            connection.state = "unreachable"
        sessions = snap.by_session()
        rows = [self._run_row(r, sessions.get(r.request_id, []) if snap.connected else None) for r in snap.runs]
        if status_filter:
            rows = [r for r in rows if r.status == status_filter]
        keys: dict[str, Callable[[RunRow], Any]] = {
            "started": lambda r: r.started_at or "",
            "cost": lambda r: r.cost if r.cost is not None else -1,
            "duration": lambda r: r.duration_ms if r.duration_ms is not None else -1,
            "quality": lambda r: r.quality if r.quality is not None else -1,
            "tokens": lambda r: r.tokens if r.tokens is not None else -1,
        }
        rows.sort(key=keys.get(sort, keys["started"]), reverse=True)
        total = len(rows)
        first = (page - 1) * page_size
        return RunsOut(connection=connection, rows=rows[first:first + page_size], total=total, page=page, page_size=page_size)

    # ---------------------------------------------------------------- run detail

    async def run_detail(self, workspace_id: str, request_id: str) -> Optional[RunDetailOut]:
        run = await self.local.run_by_id(workspace_id, request_id)
        if run is None:
            return None
        status, connection = await self.connection()
        detail = RunDetailOut(
            connection=connection, run=self._run_row(run, None),
            source_count=run.source_count, workers=run.workers,
            scores=[RunScore(name=k, value=round(v, 4), source="edrak") for k, v in sorted(run.scores.items())],
        )
        if not status.connected:
            return detail
        try:
            raw_traces = await self.reader.session_traces(workspace_id, request_id)
        except LangfuseUnavailable as exc:
            logger.warning("Usage: could not read run %s from Langfuse (%s)", request_id, exc.state)
            detail.connection.state = "unreachable"
            return detail

        traces = [trace_from(t) for t in raw_traces]
        observations = [(t, o) for t in raw_traces for o in (t.get("observations") or []) if isinstance(o, dict)]
        gens = [generation_from({**o, "traceId": o.get("traceId") or t.get("id")}, with_io=True)
                for t, o in observations if str(o.get("type", "")).upper() == "GENERATION"]
        attach_sessions(gens, traces)

        starts = [g.start for g in gens if g.start] + [t.timestamp for t in traces if t.timestamp]
        if run.started_at:
            starts.append(run.started_at)
        origin = min(starts) if starts else None

        def offset(value: Optional[datetime]) -> Optional[float]:
            return round((value - origin).total_seconds() * 1000, 1) if value and origin else None

        detail.run = self._run_row(run, gens)
        detail.agents = _breakdown(gens, lambda g: g.agent)
        detail.resumed = len(traces) > 1
        detail.langfuse_url = self._session_url(status, request_id)
        detail.traces = [
            RunTrace(id=t.id, name=t.name, started_at=iso(t.timestamp), url=self._trace_url(status, t.id, t.html_path))
            for t in sorted(traces, key=lambda t: t.timestamp or datetime.min.replace(tzinfo=timezone.utc))
        ]

        ordered = sorted(gens, key=lambda g: g.start or datetime.max.replace(tzinfo=timezone.utc))
        detail.generations = [
            RunGeneration(
                id=g.id, trace_id=g.trace_id, name=g.name, agent=g.agent, step=g.step, model=g.model,
                prompt=g.prompt, start_ms=offset(g.start), latency_ms=g.latency_ms, ttft_ms=g.ttft_ms,
                input_tokens=g.input_tokens, output_tokens=g.output_tokens, cost=g.cost,
                cost_source=g.cost_source, error=g.error, status_message=g.status_message,
                input_preview=g.input_preview, output_preview=g.output_preview,
            )
            for g in ordered
        ]

        lanes: dict[str, list[Generation]] = defaultdict(list)
        for g in ordered:
            if g.start:
                lanes[g.agent].append(g)
        span_end = 0.0
        for agent, items in lanes.items():
            segments = []
            for g in items:
                start_ms = offset(g.start) or 0.0
                end_ms = offset(g.end) if g.end else start_ms + (g.latency_ms or 0)
                end_ms = max(end_ms or start_ms, start_ms)
                span_end = max(span_end, end_ms)
                segments.append(LaneSegment(id=g.id, start_ms=start_ms, end_ms=end_ms, error=g.error))
            detail.lanes.append(Lane(
                agent=agent, calls=len(items), cost=_sum_cost(items),
                first_ms=segments[0].start_ms, last_ms=max(s.end_ms for s in segments), segments=segments,
            ))
        detail.lanes.sort(key=lambda lane: lane.first_ms)

        for _trace, obs in observations:
            name = str(obs.get("name") or "")
            if name not in GRAPH_STEPS or str(obs.get("type", "")).upper() == "GENERATION":
                continue
            start_ms, end_ms = offset(parse_ts(obs.get("startTime"))), offset(parse_ts(obs.get("endTime")))
            if start_ms is None:
                continue
            end_ms = max(end_ms if end_ms is not None else start_ms, start_ms)
            span_end = max(span_end, end_ms)
            detail.steps.append(StepSpan(name=name, start_ms=start_ms, end_ms=end_ms))
        detail.steps.sort(key=lambda s: s.start_ms)
        detail.steps = detail.steps[:MAX_STEPS]
        detail.span_ms = span_end

        local_names = {s.name for s in detail.scores}
        for trace in raw_traces:
            for score in trace.get("scores") or []:
                if not isinstance(score, dict) or score.get("name") in local_names:
                    continue
                value = score.get("value")
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    detail.scores.append(RunScore(
                        name=str(score.get("name")), value=round(float(value), 4), source="langfuse",
                        comment=score.get("comment"),
                    ))
                    local_names.add(str(score.get("name")))
        return detail


def build_service() -> UsageService:
    """The service the API uses: demo data when USAGE_DEMO is on, else Langfuse + the database."""
    from edrak.usage import langfuse_reader

    from edrak.core.config import settings

    env = os.getenv("USAGE_DEMO", "").strip().lower()
    demo = env in {"1", "true", "yes", "on"} if env else bool(getattr(settings, "USAGE_DEMO", False))
    if demo:
        from edrak.usage.demo import DemoLocalSource, DemoReader

        return UsageService(DemoReader(), DemoLocalSource(), demo=True)
    return UsageService(langfuse_reader.reader, DbLocalSource())
