"""Response models for /api/usage."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

RangeKey = Literal["24h", "7d", "30d", "90d"]
ConnectionState = Literal["connected", "not_configured", "unreachable", "auth_failed", "error", "not_found", "demo"]


class ConnectionOut(BaseModel):
    state: ConnectionState
    host: Optional[str] = None
    project_name: Optional[str] = None
    detail: str = ""
    demo: bool = False
    langfuse_url: Optional[str] = None


class Kpi(BaseModel):
    value: Optional[float] = None
    previous: Optional[float] = None
    delta_pct: Optional[float] = None
    estimated: bool = False


class KpisOut(BaseModel):
    spend: Kpi
    runs: Kpi
    cost_per_run: Kpi
    tokens: Kpi
    llm_calls: Kpi
    avg_duration_ms: Kpi
    success_rate: Kpi
    avg_quality: Kpi
    error_rate: Kpi
    p95_latency_ms: Kpi


class SeriesPoint(BaseModel):
    t: str
    cost: Optional[float] = None
    tokens: Optional[int] = None
    calls: Optional[int] = None
    errors: Optional[int] = None
    runs: int = 0


class BreakdownRow(BaseModel):
    key: str
    cost: Optional[float] = None
    cost_estimated: bool = False
    tokens_in: int = 0
    tokens_out: int = 0
    calls: int = 0
    errors: int = 0
    p50_ms: Optional[float] = None
    p95_ms: Optional[float] = None
    share: Optional[float] = None


class Insight(BaseModel):
    """A plain-language finding. The page renders ``id`` + ``params`` in the reader's language."""

    id: str
    tone: Literal["positive", "neutral", "warning"] = "neutral"
    params: dict[str, Any] = Field(default_factory=dict)


class QualityPoint(BaseModel):
    request_id: str
    title: str
    quality: float
    cost: Optional[float] = None
    started_at: Optional[str] = None


class QualityOut(BaseModel):
    metrics: dict[str, float] = Field(default_factory=dict)
    points: list[QualityPoint] = Field(default_factory=list)
    series: list[dict[str, Any]] = Field(default_factory=list)


class CostCoverage(BaseModel):
    langfuse: int = 0
    estimated: int = 0
    unknown: int = 0
    unpriced_models: list[str] = Field(default_factory=list)


class OverviewOut(BaseModel):
    connection: ConnectionOut
    range: RangeKey
    start: str
    end: str
    bucket: Literal["hour", "day"]
    kpis: KpisOut
    series: list[SeriesPoint]
    insights: list[Insight]
    breakdown: dict[str, list[BreakdownRow]]
    quality: QualityOut
    cost_coverage: CostCoverage
    truncated: bool = False


class RunRow(BaseModel):
    request_id: str
    title: str
    use_case: Optional[str] = None
    launched_by: Optional[str] = None
    status: str
    stage: Optional[str] = None
    started_at: Optional[str] = None
    duration_ms: Optional[int] = None
    cost: Optional[float] = None
    cost_estimated: bool = False
    tokens: Optional[int] = None
    llm_calls: Optional[int] = None
    errors: Optional[int] = None
    agents: list[str] = Field(default_factory=list)
    quality: Optional[float] = None
    brief_id: Optional[str] = None


class RunsOut(BaseModel):
    connection: ConnectionOut
    rows: list[RunRow]
    total: int
    page: int
    page_size: int


class RunGeneration(BaseModel):
    id: str
    trace_id: Optional[str] = None
    name: str
    agent: str
    step: Optional[str] = None
    model: str
    prompt: Optional[str] = None
    start_ms: Optional[float] = None
    latency_ms: Optional[float] = None
    ttft_ms: Optional[float] = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost: Optional[float] = None
    cost_source: str = "unknown"
    error: bool = False
    status_message: Optional[str] = None
    input_preview: Optional[str] = None
    output_preview: Optional[str] = None


class LaneSegment(BaseModel):
    id: str
    start_ms: float
    end_ms: float
    error: bool = False


class Lane(BaseModel):
    agent: str
    calls: int
    cost: Optional[float] = None
    first_ms: float
    last_ms: float
    segments: list[LaneSegment]


class StepSpan(BaseModel):
    name: str
    start_ms: float
    end_ms: float


class RunScore(BaseModel):
    name: str
    value: float
    source: Literal["edrak", "langfuse"]
    comment: Optional[str] = None


class RunTrace(BaseModel):
    id: str
    name: str
    started_at: Optional[str] = None
    url: Optional[str] = None


class RunDetailOut(BaseModel):
    connection: ConnectionOut
    run: RunRow
    source_count: int = 0
    workers: dict[str, str] = Field(default_factory=dict)
    agents: list[BreakdownRow] = Field(default_factory=list)
    lanes: list[Lane] = Field(default_factory=list)
    steps: list[StepSpan] = Field(default_factory=list)
    span_ms: float = 0
    generations: list[RunGeneration] = Field(default_factory=list)
    scores: list[RunScore] = Field(default_factory=list)
    traces: list[RunTrace] = Field(default_factory=list)
    langfuse_url: Optional[str] = None
    resumed: bool = False
