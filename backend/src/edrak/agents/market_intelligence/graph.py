import re
from datetime import datetime
from urllib.parse import urlparse

from langgraph.graph import END, START, StateGraph

from edrak.agents.market_intelligence.nodes import (
    begin_trace,
    bind_trace_context,
    conclude,
    end_trace,
    fill_gaps,
    log_block,
    output_node,
    reset_trace_context,
    task_executor,
    task_planner,
)
from edrak.agents.market_intelligence.state import MarketAgentState, empty_market_state
from edrak.contracts import (
    Evidence,
    EvidenceRef,
    Finding,
    FindingCategory,
    ResearchTask,
    SourceType,
    WorkerResult,
    WorkerStatus,
    WorkerType,
    utcnow,
)
from edrak.contracts.vocabulary import competitor_names

_STATUS_CONFIDENCE = {
    WorkerStatus.COMPLETED: 0.8,
    WorkerStatus.PARTIAL: 0.55,
    WorkerStatus.NO_EVIDENCE: 0.2,
    WorkerStatus.FAILED: 0.0,
}

_STATUS_ERROR = {
    WorkerStatus.COMPLETED: "",
    WorkerStatus.PARTIAL: "",
    WorkerStatus.NO_EVIDENCE: "No usable market evidence was collected.",
    WorkerStatus.FAILED: "Market research failed to produce findings.",
}

_DATE_RE = re.compile(
    r"\b(20\d{2}-\d{2}-\d{2})\b"
    r"|\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+20\d{2})\b",
    re.I,
)
_PUBLISHER_TAIL = re.compile(
    r"(intelligence|research|security|labs|group|capital)$",
    re.I,
)
_CLOSE_TASKS = {"comparison", "momentum", "implication"}


def task_router(state: MarketAgentState) -> str:
    """Route: more tasks -> executor; skipped tasks -> one retry pass; else conclude.

    A retry is for skipped tasks only. Gaps from finished tasks, such as a
    missing adoption stage, are not fixed by searching again.
    """
    idx = state.get("current_task_idx", 0)
    task_list = state.get("task_list", [])
    remaining = [task for task in task_list[idx:] if task["status"] in ("pending", "running")]
    if remaining:
        label = remaining[0]["description"][:50]
        print(f"\n  [market_intelligence] TASK ROUTER: Next task: {label}")
        return "task_executor"
    skipped = [task for task in task_list if task.get("status") == "skipped"]
    if skipped and not state.get("gap_fill_done"):
        print(f"\n  [market_intelligence] TASK ROUTER: {len(skipped)} skipped task(s) -- searching again")
        return "fill_gaps"
    print("\n  [market_intelligence] TASK ROUTER: All tasks complete -- proceeding to conclude")
    return "conclude"


def build_graph():
    """
    Graph:
      task_planner
        -> task_executor  (every open task, TASK_BATCH at a time)
        -> fill_gaps once, when tasks were skipped, then the same executor again
        -> conclude
        -> output_node
    """
    graph = StateGraph(MarketAgentState)

    graph.add_node("task_planner", task_planner)
    graph.add_node("task_executor", task_executor)
    graph.add_node("fill_gaps", fill_gaps)
    graph.add_node("conclude", conclude)
    graph.add_node("output_node", output_node)

    graph.add_edge(START, "task_planner")
    graph.add_edge("task_planner", "task_executor")
    graph.add_conditional_edges(
        "task_executor",
        task_router,
        {
            "task_executor": "task_executor",
            "fill_gaps": "fill_gaps",
            "conclude": "conclude",
        },
    )
    graph.add_edge("fill_gaps", "task_executor")
    graph.add_edge("conclude", "output_node")
    graph.add_edge("output_node", END)

    return graph.compile()


_COMPILED_GRAPH = None


def get_graph():
    """Reuse one compiled graph across tasks in a process."""
    global _COMPILED_GRAPH
    if _COMPILED_GRAPH is None:
        _COMPILED_GRAPH = build_graph()
    return _COMPILED_GRAPH


def format_task_context(task: ResearchTask) -> str:
    """Flatten the shared request context into the agent's private string field."""
    profile = task.company_profile
    ctx = task.business_context
    lines = [f"Company: {profile.name}"]
    if profile.aliases:
        lines.append(f"Aliases: {', '.join(profile.aliases)}")
    if profile.products:
        lines.append(f"Products: {', '.join(profile.products)}")
    if profile.notes:
        lines.append(profile.notes)
    lines.append(f"Use case: {ctx.use_case.value}")
    competitors = competitor_names(ctx)
    if competitors:
        lines.append(f"Competitors: {', '.join(competitors)}")
    if ctx.markets:
        lines.append(f"Markets: {', '.join(ctx.markets)}")
    if ctx.offering:
        lines.append(f"Offering: {ctx.offering}")
    if ctx.target_customers:
        lines.append(f"Target customers: {ctx.target_customers}")
    if ctx.focus_areas:
        lines.append(f"Focus areas: {', '.join(ctx.focus_areas)}")
    lines.append(f"Task focus: {task.focus}")
    if ctx.constraints:
        lines.append(f"Constraints: {', '.join(ctx.constraints)}")
    return "\n".join(lines)


def publisher_from_url(url: str) -> str:
    """Host label. mordorintelligence.com becomes Mordor Intelligence."""
    host = urlparse(url or "").netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    label = host.split(".")[0] if host else ""
    if not label:
        return ""
    label = _PUBLISHER_TAIL.sub(r" \1", label)
    return " ".join(part.capitalize() for part in re.split(r"[\s_-]+", label) if part)


def published_at_from(*parts: str) -> str:
    """A date already written on the hit. A bare year is not a publish date."""
    blob = " ".join(part for part in parts if part)
    match = _DATE_RE.search(blob)
    return match.group(0) if match else ""


def _evidence_from_private_item(item: dict) -> Evidence:
    """The fact is this page's own excerpt, never another source's quote."""
    source = item.get("source", "")
    text = (item.get("text") or item.get("excerpt") or "").strip()
    fact = (text or "Source text was not retained.")[:800]
    excerpt = text[:2000] or None
    title = str(item.get("title") or "").strip()
    published = str(item.get("published_at") or "").strip() or published_at_from(
        title,
        str(item.get("snippet") or ""),
        text,
    )
    if item.get("type") == "url":
        metadata = {"published_at": published} if published else {}
        return Evidence(
            source_type=SourceType.WEB_PAGE,
            source_url=source or None,
            source_title=title or None,
            publisher=publisher_from_url(source) or None,
            extracted_fact=fact,
            excerpt=excerpt,
            page_text=text or None,
            metadata=metadata,
        )
    metadata = {"endpoint": source} if source else {}
    if published:
        metadata["published_at"] = published
    return Evidence(
        source_type=SourceType.OTHER,
        extracted_fact=fact,
        excerpt=excerpt,
        page_text=text or None,
        metadata=metadata,
    )


def worker_result_from_state(
    task: ResearchTask,
    state: MarketAgentState,
    started_at: datetime | None = None,
) -> WorkerResult:
    started = started_at or utcnow()
    evidence: list[Evidence] = []
    findings: list[Finding] = []
    # One record per page excerpt. Claims citing the same excerpt share its ID;
    # each claim used to get its own copy of the page.
    by_source: dict[tuple[str, str, str], Evidence] = {}

    for item in state.get("market_findings", []):
        claim = item.get("claim", "").strip()
        if not claim or claim.lower().startswith("data retrieved for"):
            continue
        raw_evidence = item.get("evidence", [])
        refs: list[EvidenceRef] = []
        for raw in raw_evidence:
            key = (
                str(raw.get("type") or ""),
                str(raw.get("source") or ""),
                str(raw.get("text") or raw.get("excerpt") or ""),
            )
            ev = by_source.get(key)
            if ev is None:
                ev = _evidence_from_private_item(raw)
                by_source[key] = ev
                evidence.append(ev)
            if all(ref.evidence_id != ev.evidence_id for ref in refs):
                refs.append(EvidenceRef(evidence_id=ev.evidence_id))
        stored = item.get("confidence")
        # A finding carries the confidence its analysis node computed. The
        # fallback is deliberately low: this path receives private evidence
        # items rather than analysed claims, so a missing value means nothing
        # scored it, and claiming mid-confidence would overstate the finding.
        confidence_value = float(stored) if isinstance(stored, (int, float)) else 0.35
        limitations = [
            text.strip()
            for text in (item.get("limitations") or [])
            if isinstance(text, str) and text.strip()
        ]
        task_name = item.get("task") or ""
        if task_name and task_name not in _CLOSE_TASKS:
            limitations.append(f"Derived from research task: {task_name}")
        findings.append(
            Finding(
                statement=claim,
                statement_ar=(item.get("claim_ar") or "").strip(),
                category=FindingCategory.MARKET_SIGNAL,
                evidence_refs=refs,
                confidence=confidence_value,
                limitations=limitations,
            )
        )

    report = state.get("final_report") or {}
    summary = report.get("task_summary") or {}
    skipped = summary.get("skipped", 0)
    gaps = [gap for gap in (report.get("gaps") or state.get("market_gaps") or []) if gap]
    gaps_ar = [item.strip() if isinstance(item, str) else "" for item in (report.get("gaps_ar") or [])]
    if len(gaps_ar) < len(gaps):
        gaps_ar.extend([""] * (len(gaps) - len(gaps_ar)))
    gaps_ar = gaps_ar[: len(gaps)]
    if not findings and not gaps:
        gaps = ["No market findings were produced."]
        gaps_ar = [""]

    if not findings:
        status = WorkerStatus.NO_EVIDENCE if (skipped or gaps) else WorkerStatus.FAILED
    elif gaps or skipped:
        status = WorkerStatus.PARTIAL
    else:
        status = WorkerStatus.COMPLETED

    if findings:
        confidence = sum(finding.confidence or 0.0 for finding in findings) / len(findings)
    else:
        confidence = _STATUS_CONFIDENCE[status]

    result = WorkerResult(
        task_id=task.task_id,
        worker=task.worker,
        status=status,
        attempt=task.attempt,
        findings=findings,
        evidence=evidence,
        gaps=gaps,
        gaps_ar=gaps_ar,
        confidence=round(confidence, 2),
        started_at=started,
        completed_at=utcnow(),
        error=_STATUS_ERROR[status],
    )
    log_block("market_intelligence", "OUTPUT", result.model_dump_json(indent=2))
    return result


def run(task: ResearchTask) -> WorkerResult:
    """Accept ResearchTask, run the market graph, return WorkerResult."""
    started_at = utcnow()
    app = get_graph()
    trace_token = bind_trace_context(
        str(task.parent_request_id),
        str(task.task_id),
        task.attempt,
    )
    trace_run_id = str(task.parent_request_id)
    begin_trace(trace_run_id)
    try:
        final_state = app.invoke(
            empty_market_state(
                run_id=task.parent_request_id,
                goal=task.goal,
                business_context=format_task_context(task),
            ),
            config={
                "recursion_limit": 100,
                "configurable": {"thread_id": f"market-{task.task_id}"},
            },
        )
    finally:
        end_trace(trace_run_id)
        reset_trace_context(trace_token)
    return worker_result_from_state(task, final_state, started_at=started_at)


class MarketIntelligence:
    """Domain worker satisfying the shared Worker protocol."""

    worker_type = WorkerType.MARKET_INTELLIGENCE

    def run(self, task: ResearchTask) -> WorkerResult:
        return run(task)
