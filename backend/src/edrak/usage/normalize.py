"""Flatten raw Langfuse objects into the records the Usage tab aggregates.

Langfuse field names moved between server versions (``usage`` vs ``usageDetails``, ``totalCost``
vs ``calculatedTotalCost`` vs ``costDetails``), so every read goes through a fallback chain here
and the rest of the package only sees ``Generation`` and ``Trace``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

from edrak.usage.pricing import estimate_cost

# Agent names as get_chat_model / agent_scope write them, folded to one key per agent.
_AGENT_ALIASES = {
    "competitor_intelligence": "competitor",
    "market_intelligence": "market",
    "internal_intelligence": "internal",
    "customer_trends_intelligence": "customer_trends",
    "supervisor": "orchestrator",
    "planner": "orchestrator",
    "crosssignal": "cross_signal",
    "decisionanalysis": "decision_analysis",
}

# LangGraph node names in orchestration/graph.py, the "steps" of a run.
GRAPH_STEPS = (
    "plan", "dispatch", "verify", "metrics", "human_review", "cross_signal",
    "decision_analysis", "replan", "exhausted", "finalize",
)

PREVIEW_CHARS = 1500


def parse_ts(value: Any) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def agent_key(raw: Any) -> str:
    name = str(raw or "").strip().lower()
    if name.startswith("agent:"):
        name = name[len("agent:"):]
    if name.startswith("agent-"):
        name = name[len("agent-"):]
    name = name.replace("-", "_").replace(" ", "_")
    if not name:
        return "default"
    return _AGENT_ALIASES.get(name, _AGENT_ALIASES.get(name.replace("_", ""), name))


def _num(*values: Any) -> Optional[float]:
    for value in values:
        if value is None or isinstance(value, bool):
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def _int(*values: Any) -> Optional[int]:
    number = _num(*values)
    return int(number) if number is not None else None


def _prefixed_sum(usage: dict[str, Any], prefix: str) -> Optional[float]:
    """Sum of Langfuse usage keys ``<prefix>`` and ``<prefix>_*`` (e.g. output + output_reasoning)."""
    values = [_num(v) for k, v in usage.items() if k == prefix or k.startswith(prefix + "_")]
    values = [v for v in values if v is not None]
    return sum(values) if values else None


def _dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def preview(value: Any, limit: int = PREVIEW_CHARS) -> Optional[str]:
    """A short readable rendering of a generation's input or output."""
    if value is None:
        return None
    if isinstance(value, str) and value[:1] in ("[", "{"):
        # v2 observations return input/output as raw JSON strings.
        try:
            value = json.loads(value)
        except ValueError:
            pass
    if isinstance(value, list) and value and all(isinstance(m, dict) for m in value):
        parts = []
        for message in value:
            role = message.get("role") or message.get("type") or ""
            content = message.get("content")
            if isinstance(content, list):
                content = " ".join(str(c.get("text", c)) if isinstance(c, dict) else str(c) for c in content)
            parts.append(f"[{role}] {content}" if role else str(content))
        text = "\n\n".join(parts)
    elif isinstance(value, dict) and "content" in value and len(value) <= 4:
        text = str(value.get("content"))
    elif isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, indent=1, default=str)
        except (TypeError, ValueError):
            text = str(value)
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


@dataclass
class Generation:
    id: str
    trace_id: Optional[str]
    name: str
    start: Optional[datetime]
    end: Optional[datetime]
    model: str
    agent: str
    feature: Optional[str]
    step: Optional[str]
    prompt: Optional[str]
    input_tokens: int
    output_tokens: int
    total_tokens: int
    cached_tokens: int
    cost: Optional[float]
    cost_source: str  # langfuse | estimated | unknown
    latency_ms: Optional[float]
    ttft_ms: Optional[float]
    error: bool
    level: str
    status_message: Optional[str]
    input_preview: Optional[str] = None
    output_preview: Optional[str] = None
    session_id: Optional[str] = None  # filled from the trace


@dataclass
class Trace:
    id: str
    name: str
    session_id: Optional[str]
    user_id: Optional[str]
    timestamp: Optional[datetime]
    tags: list[str] = field(default_factory=list)
    total_cost: Optional[float] = None
    latency_s: Optional[float] = None
    html_path: Optional[str] = None
    agents: list[str] = field(default_factory=list)

    @property
    def is_pipeline(self) -> bool:
        return self.name.startswith("edrak-analysis-") or "orchestration" in self.tags


def generation_from(raw: dict[str, Any], *, with_io: bool = False) -> Generation:
    metadata = _dict(raw.get("metadata"))
    usage = _dict(raw.get("usageDetails")) or {}
    legacy = _dict(raw.get("usage"))
    # v2 rows carry inputUsage / outputUsage: the sums of every input_* / output_* usage key, so
    # reasoning tokens (``output_reasoning``, billed as output) and cache reads are counted.
    input_tokens = _int(
        raw.get("inputUsage"), _prefixed_sum(usage, "input"),
        usage.get("prompt_tokens"), usage.get("input_tokens"),
        legacy.get("input"), raw.get("promptTokens"),
    ) or 0
    output_tokens = _int(
        raw.get("outputUsage"), _prefixed_sum(usage, "output"),
        usage.get("completion_tokens"), usage.get("output_tokens"),
        legacy.get("output"), raw.get("completionTokens"),
    ) or 0
    total_tokens = _int(
        raw.get("totalUsage"), usage.get("total"), legacy.get("total"), raw.get("totalTokens"),
    ) or (input_tokens + output_tokens)
    cached_tokens = _int(
        usage.get("input_cached_tokens"), usage.get("cache_read_input_tokens"),
        usage.get("input_cache_read"), usage.get("cached_tokens"),
    ) or 0

    costs = _dict(raw.get("costDetails"))
    # v2 observations report the call's cost as ``totalCost``; v1 as ``calculatedTotalCost``.
    # ``totalPrice`` is the model's unit price in v2, never the call's cost, so it is not read.
    reported = _num(raw.get("totalCost"), raw.get("calculatedTotalCost"), costs.get("total"))
    model = str(raw.get("model") or raw.get("providedModelName") or metadata.get("ls_model_name") or "unknown")
    if reported is not None and reported > 0:
        cost, source = reported, "langfuse"
    else:
        estimated = estimate_cost(model, input_tokens, output_tokens, cached_tokens)
        if estimated is not None:
            cost, source = estimated, "estimated"
        elif reported == 0 and (input_tokens or output_tokens) == 0:
            cost, source = 0.0, "langfuse"
        else:
            cost, source = None, "unknown"

    start, end = parse_ts(raw.get("startTime")), parse_ts(raw.get("endTime"))
    latency = _num(raw.get("latency"))
    latency_ms = latency * 1000 if latency is not None else (
        (end - start).total_seconds() * 1000 if start and end else None
    )
    ttft = _num(raw.get("timeToFirstToken"))
    if ttft is None and start and raw.get("completionStartTime"):
        first = parse_ts(raw.get("completionStartTime"))
        ttft = (first - start).total_seconds() if first else None

    prompt_name = raw.get("promptName") or metadata.get("prompt_name")
    prompt_version = raw.get("promptVersion") or metadata.get("prompt_version")
    prompt = f"{prompt_name}@v{prompt_version}" if prompt_name and prompt_version else (prompt_name or None)

    tags = metadata.get("langfuse_tags") or []
    agent = metadata.get("agent")
    if not agent and isinstance(tags, list):
        agent = next((t for t in tags if isinstance(t, str) and t.startswith("agent:")), None)
    level = str(raw.get("level") or "DEFAULT").upper()

    return Generation(
        id=str(raw.get("id") or ""),
        trace_id=raw.get("traceId"),
        name=str(raw.get("name") or "generation"),
        start=start,
        end=end,
        model=model,
        agent=agent_key(agent),
        feature=metadata.get("feature"),
        step=metadata.get("langgraph_node"),
        prompt=prompt,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        cached_tokens=cached_tokens,
        cost=cost,
        cost_source=source,
        latency_ms=latency_ms,
        ttft_ms=ttft * 1000 if ttft is not None else None,
        error=level == "ERROR",
        level=level,
        status_message=raw.get("statusMessage"),
        input_preview=preview(raw.get("input")) if with_io else None,
        output_preview=preview(raw.get("output")) if with_io else None,
    )


def trace_from(raw: dict[str, Any]) -> Trace:
    tags = [t for t in (raw.get("tags") or []) if isinstance(t, str)]
    return Trace(
        id=str(raw.get("id") or ""),
        name=str(raw.get("name") or ""),
        session_id=raw.get("sessionId"),
        user_id=raw.get("userId"),
        timestamp=parse_ts(raw.get("timestamp")),
        tags=tags,
        total_cost=_num(raw.get("totalCost")),
        latency_s=_num(raw.get("latency")),
        html_path=raw.get("htmlPath"),
        agents=sorted({agent_key(t) for t in tags if t.startswith("agent:")}),
    )


def attach_sessions(generations: Iterable[Generation], traces: Iterable[Trace]) -> None:
    """Copy each trace's session id, and its feature when the generation has none, onto its generations."""
    by_id = {t.id: t for t in traces}
    for gen in generations:
        trace = by_id.get(gen.trace_id or "")
        if trace is None:
            continue
        gen.session_id = trace.session_id
        if not gen.feature:
            gen.feature = "pipeline" if trace.is_pipeline else None
        if gen.agent == "default" and len(trace.agents) == 1:
            gen.agent = trace.agents[0]
