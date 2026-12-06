"""Demo data for the Usage tab (USAGE_DEMO=1, development only).

Generates a deterministic 90-day history of analysis runs and the Langfuse traces, generations
and scores they would have produced, in the same JSON shape the Langfuse public API returns. The
real normalisation and aggregation code runs on it unchanged, so the page can be built and reviewed
before a Langfuse instance is connected. The page shows a "Demo data" badge whenever it is on.
"""

from __future__ import annotations

import random
import uuid
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Optional

from edrak.usage.langfuse_reader import ConnectionStatus, LangfuseReader
from edrak.usage.local import LocalRun
from edrak.usage.normalize import iso, parse_ts

DEMO_WORKSPACE = "__demo__"
_NS = uuid.UUID("6b1f3c2e-0d4a-4e8b-9c55-1a2b3c4d5e6f")

_TITLES = [
    "Competitive landscape: Gulf e-commerce", "Market entry: Saudi B2B payments", "Product launch: SME lending app",
    "Pricing pressure from new fintech entrants", "Customer sentiment on delivery times", "Expansion into Jordan",
    "Competitor feature watch: BNPL", "Retail banking churn signals", "Launch readiness: loyalty programme",
    "Egypt logistics market sizing", "Competitor hiring trends", "UAE regulatory changes for wallets",
]
_USE_CASES = ["competitive_intelligence", "market_entry_expansion", "product_launch"]
_WORKERS = {
    "competitor": "competitor_intelligence", "market": "market_intelligence",
    "internal": "internal_intelligence", "customer_trends": "customer_trends",
}
# agent -> (calls range, input tokens range, output tokens range, latency seconds range, prompt)
_AGENT_PROFILE = {
    "orchestrator": ((2, 4), (2500, 6000), (400, 1200), (3, 12), "orchestration/planner"),
    "competitor": ((5, 12), (5000, 14000), (600, 2200), (6, 30), None),
    "market": ((4, 10), (4000, 12000), (500, 1800), (5, 28), "metrics/find-numbers"),
    "internal": ((3, 7), (6000, 16000), (500, 1500), (4, 20), "internal-intelligence/synthesis"),
    "customer_trends": ((3, 8), (3000, 9000), (400, 1600), (5, 35), "customer-trends/analyze-themes"),
    "verification": ((6, 14), (3000, 7000), (200, 700), (3, 14), "evaluation/verification-assess-finding"),
    "metrics": ((2, 5), (2000, 6000), (300, 900), (3, 10), "metrics/find-numbers"),
    "cross_signal": ((1, 3), (5000, 12000), (800, 2000), (8, 25), None),
    "decision_analysis": ((1, 2), (8000, 20000), (1500, 4000), (15, 60), "decision-analysis/system"),
}
_STEP_OF = {
    "orchestrator": "plan", "competitor": "dispatch", "market": "dispatch", "internal": "dispatch",
    "customer_trends": "dispatch", "verification": "verify", "metrics": "metrics",
    "cross_signal": "cross_signal", "decision_analysis": "decision_analysis",
}
_BACKGROUND = {  # feature -> (agent, per-day rate, input, output)
    "chat": ("default", 3.0, (1500, 5000), (200, 900)),
    "company_research": ("default", 0.3, (4000, 9000), (500, 1500)),
    "competitor_kb": ("competitor", 0.6, (5000, 12000), (600, 1800)),
    "profile_import": ("default", 0.1, (3000, 8000), (500, 1200)),
}


def _rid(*parts: Any) -> str:
    return str(uuid.uuid5(_NS, ":".join(str(p) for p in parts)))


def _hex(*parts: Any) -> str:
    return uuid.uuid5(_NS, ":".join(str(p) for p in parts)).hex


def _model(rng: random.Random, when: datetime, now: datetime) -> str:
    # The team switched most agents from gpt-oss to nemotron about 40 days ago, and tried a
    # self-hosted qwen model that nobody priced.
    roll = rng.random()
    if roll < 0.03:
        return "qwen3-32b-local"
    if (now - when).days > 40:
        return "gpt-oss:120b" if roll < 0.85 else "gpt-4o-mini"
    return "nvidia/nemotron-3.5-super-vl-120b-a12b" if roll < 0.7 else "gpt-oss:120b"


# Prices Langfuse would report once they are set in Settings -> Models (USD per token).
_LANGFUSE_PRICES = {
    "gpt-4o-mini": (0.15e-6, 0.6e-6),
    "nvidia/nemotron-3.5-super-vl-120b-a12b": (0.10e-6, 0.40e-6),
}


def _generation(rng: random.Random, trace_id: str, agent: str, feature: str, start: datetime,
                model: str, tokens_in: tuple[int, int], tokens_out: tuple[int, int],
                latency: tuple[int, int], prompt: Optional[str], index: int) -> dict[str, Any]:
    inp, out = rng.randint(*tokens_in), rng.randint(*tokens_out)
    seconds = rng.uniform(*latency)
    error = rng.random() < 0.025
    # Langfuse prices some models; gpt-oss falls back to pricing.yaml (an estimate), qwen is unpriced.
    rates = _LANGFUSE_PRICES.get(model)
    cost = round(inp * rates[0] + out * rates[1], 8) if rates else 0
    metadata: dict[str, Any] = {"agent": agent, "feature": feature}
    if feature == "pipeline":
        metadata["langgraph_node"] = _STEP_OF.get(agent)
    return {
        "id": _hex(trace_id, agent, index),
        "traceId": trace_id,
        "type": "GENERATION",
        "name": "ChatOpenAI",
        "startTime": iso(start),
        "endTime": iso(start + timedelta(seconds=seconds)),
        "completionStartTime": iso(start + timedelta(seconds=seconds * rng.uniform(0.15, 0.4))),
        "model": model,
        "usageDetails": {"input": inp, "output": out, "total": inp + out},
        "costDetails": {"total": cost} if cost else {},
        "calculatedTotalCost": cost,
        "latency": seconds,
        "level": "ERROR" if error else "DEFAULT",
        "statusMessage": "Upstream timeout after 60s" if error else None,
        "promptName": prompt,
        "promptVersion": rng.choice([3, 4, 4, 5]) if prompt else None,
        "metadata": metadata,
        "input": [
            {"role": "system", "content": f"You are EDRAK's {agent.replace('_', ' ')} agent. Use only the evidence given."},
            {"role": "user", "content": "Summarise the strongest signals in the evidence pool and cite each source."},
        ],
        "output": {"role": "assistant", "content": "Three signals stand out: (1) … [E3] (2) … [E7] (3) … [E12]"},
    }


@lru_cache(maxsize=1)
def _dataset() -> dict[str, Any]:
    rng = random.Random(42)
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    runs: list[LocalRun] = []
    traces: list[dict[str, Any]] = []
    gens: list[dict[str, Any]] = []
    scores: list[dict[str, Any]] = []

    count = 0
    for day in range(91, -1, -1):
        for _ in range(rng.choice([0, 1, 1, 2, 2, 3])):
            count += 1
            start = now - timedelta(days=day, hours=rng.randint(0, 20), minutes=rng.randint(0, 59))
            if start > now:
                continue
            request_id = _rid("run", count)
            status = rng.choices(["completed", "partial", "failed", "cancelled"], [78, 12, 7, 3])[0]
            workers = rng.sample(list(_WORKERS), rng.randint(2, 4))
            agents = ["orchestrator", *workers, "verification", "metrics"]
            if status in ("completed", "partial"):
                agents += ["cross_signal", "decision_analysis"]
            resumed = status != "failed" and rng.random() < 0.3
            trace_ids = [_hex("trace", request_id, n) for n in range(2 if resumed else 1)]
            cursor = start
            dispatch_start: Optional[datetime] = None
            dispatch_end = start
            for agent in agents:
                calls, tin, tout, lat, prompt = _AGENT_PROFILE[agent]
                trace_id = trace_ids[-1] if resumed and agent in ("cross_signal", "decision_analysis") else trace_ids[0]
                if resumed and agent == "cross_signal":
                    cursor += timedelta(minutes=rng.randint(3, 25))  # waiting for the review
                parallel = agent in _WORKERS
                if parallel:
                    # The workers run side by side from the same dispatch.
                    dispatch_start = dispatch_start or cursor
                    agent_start = dispatch_start + timedelta(seconds=rng.uniform(0, 6))
                elif dispatch_start is not None:
                    cursor, dispatch_start = max(cursor, dispatch_end), None
                    agent_start = cursor
                else:
                    agent_start = cursor
                call_start = agent_start
                for i in range(rng.randint(*calls)):
                    gen = _generation(rng, trace_id, agent, "pipeline", call_start, _model(rng, start, now),
                                      tin, tout, lat, prompt, i)
                    gens.append(gen)
                    finished = parse_ts(gen["endTime"]) or call_start
                    call_start = finished + timedelta(seconds=rng.uniform(1, 6))
                if parallel:
                    dispatch_end = max(dispatch_end, call_start)
                else:
                    cursor = call_start
            end = cursor + timedelta(seconds=rng.randint(20, 90))
            for n, trace_id in enumerate(trace_ids):
                tags = ["Acme Holdings", "orchestration", *(f"agent:{a}" for a in agents)]
                traces.append({
                    "id": trace_id, "name": f"edrak-analysis-{request_id}", "sessionId": request_id,
                    "userId": DEMO_WORKSPACE, "timestamp": iso(start if n == 0 else end - timedelta(minutes=4)),
                    "tags": tags, "htmlPath": f"/project/demo/traces/{trace_id}",
                    "observations": [], "scores": [],
                })
            quality = round(min(0.97, max(0.45, rng.gauss(0.8, 0.08))), 3) if status in ("completed", "partial") else None
            run_scores = {}
            if quality is not None:
                run_scores = {
                    "quality_score": quality,
                    "citation_coverage": round(min(1, quality + rng.uniform(-0.05, 0.12)), 3),
                    "groundedness": round(min(1, quality + rng.uniform(-0.1, 0.08)), 3),
                    "source_diversity": round(rng.uniform(0.55, 0.95), 3),
                    "required_coverage": round(rng.uniform(0.6, 1.0), 3),
                }
                for name, value in run_scores.items():
                    scores.append({"id": _hex("score", request_id, name), "sessionId": request_id, "name": name,
                                   "value": value, "dataType": "NUMERIC", "timestamp": iso(end)})
            runs.append(LocalRun(
                request_id=request_id, title=rng.choice(_TITLES), use_case=rng.choice(_USE_CASES),
                launched_by=rng.choices(["user", "monitor"], [80, 20])[0], status=status,
                stage="done" if status != "failed" else "workers",
                started_at=start, completed_at=end, paused_ms=0,
                brief_id=_hex("brief", request_id) if status in ("completed", "partial") else None,
                source_count=rng.randint(18, 64) if status != "failed" else 0,
                quality=quality, scores=run_scores,
                workers={_WORKERS[w]: rng.choice(["completed", "completed", "partial"]) for w in workers},
            ))

    for feature, (agent, rate, tin, tout) in _BACKGROUND.items():
        for day in range(91, -1, -1):
            for n in range(int(rate) + (1 if rng.random() < rate % 1 else 0)):
                when = now - timedelta(days=day, hours=rng.randint(0, 23), minutes=rng.randint(0, 59))
                if when > now:
                    continue
                trace_id = _hex("bg", feature, day, n)
                traces.append({"id": trace_id, "name": f"agent-{agent}", "sessionId": None, "userId": DEMO_WORKSPACE,
                               "timestamp": iso(when), "tags": [f"agent:{agent}"], "observations": [], "scores": []})
                for i in range(rng.randint(1, 3)):
                    gens.append(_generation(rng, trace_id, agent, feature, when + timedelta(seconds=i * 12),
                                            _model(rng, when, now), tin, tout, (2, 15), None, i))

    by_trace: dict[str, list[dict[str, Any]]] = {}
    for gen in gens:
        by_trace.setdefault(gen["traceId"], []).append(gen)
    return {"runs": runs, "traces": traces, "gens": gens, "scores": scores, "by_trace": by_trace}


def _between(rows: list[dict[str, Any]], key: str, start: str, end: str) -> list[dict[str, Any]]:
    lo, hi = parse_ts(start), parse_ts(end)
    out = []
    for row in rows:
        ts = parse_ts(row.get(key))
        if ts and lo and hi and lo <= ts < hi:
            out.append(row)
    return out


def _as_workspace(row: dict[str, Any], workspace_id: str) -> dict[str, Any]:
    return {**row, "userId": workspace_id} if "userId" in row else row


class DemoReader(LangfuseReader):
    """A LangfuseReader that answers from the generated dataset instead of a server."""

    async def status(self, *, refresh: bool = False) -> ConnectionStatus:
        return ConnectionStatus("connected", host="https://langfuse.demo.local", project_id="demo", project_name="EDRAK (demo)")

    async def traces(self, workspace_id: str, start: str, end: str) -> tuple[list[dict[str, Any]], bool]:
        rows = _between(_dataset()["traces"], "timestamp", start, end)
        return [_as_workspace(r, workspace_id) for r in rows], False

    async def generations(self, workspace_id: str, start: str, end: str) -> tuple[list[dict[str, Any]], bool]:
        return _between(_dataset()["gens"], "startTime", start, end), False

    async def scores(self, workspace_id: str, start: str, end: str) -> list[dict[str, Any]]:
        return _between(_dataset()["scores"], "timestamp", start, end)

    async def session_traces(self, workspace_id: str, session_id: str) -> list[dict[str, Any]]:
        data = _dataset()
        out = []
        for trace in data["traces"]:
            if trace.get("sessionId") != session_id:
                continue
            gens = data["by_trace"].get(trace["id"], [])
            steps = []
            for name in ("plan", "dispatch", "verify", "metrics", "cross_signal", "decision_analysis"):
                own = [g for g in gens if g["metadata"].get("langgraph_node") == name]
                if own:
                    steps.append({"id": _hex("span", trace["id"], name), "type": "SPAN", "name": name,
                                  "startTime": min(g["startTime"] for g in own), "endTime": max(g["endTime"] for g in own)})
            scores = [{"name": s["name"], "value": s["value"]} for s in data["scores"] if s["sessionId"] == session_id]
            out.append({**_as_workspace(trace, workspace_id), "observations": [*steps, *gens], "scores": scores})
        return out


class DemoLocalSource:
    async def runs_between(self, workspace_id: str, start: str, end: str) -> list[LocalRun]:
        lo, hi = parse_ts(start), parse_ts(end)
        return sorted(
            (r for r in _dataset()["runs"] if r.started_at and lo and hi and lo <= r.started_at < hi),
            key=lambda r: r.started_at, reverse=True,  # type: ignore[arg-type, return-value]
        )

    async def run_by_id(self, workspace_id: str, request_id: str) -> Optional[LocalRun]:
        return next((r for r in _dataset()["runs"] if r.request_id == request_id), None)
