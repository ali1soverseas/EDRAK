"""Turning a guided form into a BusinessRequest and a draft plan."""

from __future__ import annotations

import logging
from typing import Any, Optional

from edrak.api.schemas import AnalysisForm
from edrak.contracts import (
    BusinessContext,
    BusinessRequest,
    CompanyProfile,
    ResearchPlan,
    ResearchTask,
    TriggerType,
    UseCase,
    WorkerType,
)
from edrak.db.repositories.company import industry_text, profile_contract_fields

logger = logging.getLogger(__name__)

# Source toggles on the form -> allowed source types stored on the request.
TOGGLE_TO_SOURCE_TYPES = {
    "internal_files": ["internal_kb"],
    "competitor_web": ["competitor_sites", "web_search"],
    "news_open_data": ["news", "open_data"],
    "reviews_social": ["social_forums"],
}

FOCUS_PHRASE = {
    "features": "Product features",
    "pricing": "Pricing and packaging",
    "positioning": "Positioning",
    "sentiment": "Customer sentiment",
    "demand": "Demand and market size",
    "regulation": "Regulation and licensing",
    "competition": "Competition",
    "customers": "Customers",
}


def allowed_source_types(form: AnalysisForm) -> list[str]:
    out: list[str] = []
    for toggle, types in TOGGLE_TO_SOURCE_TYPES.items():
        if form.sources.get(toggle, True):
            out += [t for t in types if t not in out]
    return out or [t for types in TOGGLE_TO_SOURCE_TYPES.values() for t in types]


def workers_for(source_types: list[str]) -> list[WorkerType]:
    """Which workers may run, given what Edrak is allowed to read for this analysis."""
    allowed = set(source_types)
    workers: list[WorkerType] = []
    if "internal_kb" in allowed:
        workers.append(WorkerType.INTERNAL_INTELLIGENCE)
    if allowed & {"competitor_sites", "web_search"}:
        workers.append(WorkerType.COMPETITOR_INTELLIGENCE)
    if allowed & {"news", "open_data"}:
        workers.append(WorkerType.MARKET_INTELLIGENCE)
    if "social_forums" in allowed:
        workers.append(WorkerType.CUSTOMER_TRENDS)
    return workers or list(WorkerType)


MAX_TITLE = 72
QUALIFIER = 40


def _clip(text: str, limit: int) -> str:
    """`text` cut at a word boundary to at most `limit` characters, with an ellipsis when cut."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0] if " " in text[: limit - 1] else text[: limit - 1]
    return cut.rstrip(" ,;:-·") + "…"


def _with(head: str, qualifier: str) -> str:
    qualifier = qualifier.strip()
    return _clip(f"{head} · {_clip(qualifier, QUALIFIER)}" if qualifier else head, MAX_TITLE)


def derive_title(form: AnalysisForm) -> str:
    """The name from the form, when the model does not name it: what is studied, then what sets it apart."""
    market, offering = form.market.strip(), form.offering.strip()
    customers = (form.target_customers or "").strip()
    focus = next((FOCUS_PHRASE[f].split(" and ")[0] for f in form.focus if f in FOCUS_PHRASE), "")
    competitors = [c.strip() for c in form.competitors if c.strip()]
    if form.use_case == UseCase.PRODUCT_LAUNCH and offering:
        return _with(f"Launch: {_clip(offering, QUALIFIER)}", market or customers)
    if form.use_case == UseCase.MARKET_ENTRY_EXPANSION and market:
        return _with(f"Expansion into {_clip(market, QUALIFIER)}", customers or offering)
    if competitors:
        names = ", ".join(competitors[:2]) + (f" +{len(competitors) - 2}" if len(competitors) > 2 else "")
        return _with(f"Competitors: {_clip(names, QUALIFIER)}", focus or market)
    return _clip(form.goal, MAX_TITLE) or "Untitled analysis"


def standard_inputs(form: AnalysisForm, company: dict[str, Any]) -> dict[str, Any]:
    """Competitors, markets, offering and target customers, under one set of names for every use case.

    Competitors come from the form; when the form names none, the competitors the company tracks
    (from onboarding or the watchlist) are used.
    """
    competitors = []
    known = {c["name"].lower(): c for c in company.get("competitors") or []}
    names = [n for n in form.competitors if n.strip()] or [c["name"] for c in company.get("competitors") or []]
    for name in names:
        name = name.strip()
        if not name or name.lower() in {c["name"].lower() for c in competitors}:
            continue
        entity = known.get(name.lower())
        competitors.append({
            "name": name,
            "entity_id": entity["entity_id"] if entity else None,
            "website": (entity or {}).get("website")
            or next((l["url"] for l in (entity or {}).get("links", []) if l["platform"] == "website"), None)
            or (f"https://{entity['website_domain']}" if (entity or {}).get("website_domain") else None),
            "social_accounts": [
                {"platform": l["platform"], "url": l["url"]}
                for l in (entity or {}).get("links", []) if l["platform"] != "website"
            ],
            "discovered_by": (entity or {}).get("discovered_by", "user"),
        })
    markets = [m.strip() for m in form.market.replace(";", ",").split(",") if m.strip()]
    if not markets and form.use_case != UseCase.MARKET_ENTRY_EXPANSION:
        # Without a market named, the analysis is about where the company already sells.
        markets = [m["name"] for m in company.get("markets") or [] if m.get("relation") == "serves"]
    return {
        "competitors": competitors,
        "markets": markets,
        "offering": form.offering.strip() or None,
        "target_customers": (form.target_customers or "").strip() or None,
    }


NVIDIA_DEMO_NAMES = frozenset({"nvidia", "nvda", "nvidia corporation"})


def is_nvidia_demo_company(name: str) -> bool:
    """Whether the workspace's company is NVIDIA, the one company the bundled mock sources describe."""
    return " ".join((name or "").lower().split()) in NVIDIA_DEMO_NAMES


def build_request(
    *,
    request_id: str,
    form: AnalysisForm,
    company: dict[str, Any],
    workspace_id: str,
    trigger: TriggerType = TriggerType.ON_DEMAND,
    rejection_feedback: Optional[str] = None,
) -> tuple[BusinessRequest, dict[str, Any]]:
    inputs = standard_inputs(form, company)
    profile_fields = profile_contract_fields(company)
    known_profile = set(CompanyProfile.model_fields)
    db_config = getattr(form, "db_config", None) or company.get("db_config")
    api_config = getattr(form, "api_config", None) or company.get("api_config")

    # The company's saved sources (Company profile > Data sources) come in `company`. Without them, the NVIDIA
    # demo's mock database and REST API are attached for a workspace whose company is NVIDIA, and never for another
    # company, an unnamed one, or a goal that only mentions an NVIDIA product.
    from pathlib import Path
    import json
    from edrak.contracts.request import DatabaseConnectionConfig, RESTAPIConfig

    repo_root = Path(__file__).resolve().parents[4]
    mock_db_file = repo_root / "mock_services" / "nvidia" / "nvidia_enterprise.db"
    mock_spec_file = repo_root / "mock_services" / "nvidia" / "nvidia_openapi_spec.json"

    company_name = (company.get("name") or "").lower()
    is_nvidia = is_nvidia_demo_company(company_name)

    if not db_config and is_nvidia and mock_db_file.exists():
        db_config = DatabaseConnectionConfig(
            db_id="nvidia_enterprise_db",
            connection_uri=f"sqlite:///{mock_db_file.as_posix()}",
            allowed_tables=["gpu_products", "enterprise_deals", "software_arr"],
            description="NVIDIA Enterprise relational database (hardware pricing, deals, software ARR).",
        )
        logger.info("Auto-attached mock relational database for %s: %s", company.get("name"), db_config.db_id)

    if not api_config and is_nvidia and mock_spec_file.exists():
        spec_inline = None
        try:
            with open(mock_spec_file, "r", encoding="utf-8") as f:
                spec_inline = json.load(f)
        except Exception as e:
            logger.warning("Could not load mock OpenAPI spec: %s", e)
        api_config = RESTAPIConfig(
            api_id="nvidia_ops_api",
            base_url="http://127.0.0.1:8088",
            openapi_spec_inline=spec_inline,
            description="NVIDIA operational cluster telemetry and deal desk microservices API.",
        )
        logger.info("Auto-attached mock REST API for %s: %s", company.get("name"), api_config.api_id)

    profile = CompanyProfile(
        **{k: v for k, v in profile_fields.items() if k in known_profile},
        workspace_id=workspace_id,
        db_config=db_config,
        api_config=api_config,
    )
    focus_areas = [FOCUS_PHRASE.get(f, f) for f in form.focus if f in FOCUS_PHRASE]
    context: dict[str, Any] = {
        "use_case": form.use_case,
        # targets is the contract's list of companies to compare against: competitors only.
        "targets": [c["name"] for c in inputs["competitors"]],
        "focus_areas": focus_areas,
        "time_window_days": form.time_window_days,
        "trigger": trigger,
    }
    context_fields = set(BusinessContext.model_fields)
    for key in ("competitors", "markets", "offering", "target_customers"):
        if key in context_fields:
            context[key] = inputs[key]
    extras: dict[str, Any] = {
        "allowed_source_types": allowed_source_types(form),
        # Until every worker reads the standard fields, they also travel here.
        "markets": inputs["markets"],
        "offering": inputs["offering"],
        "target_customers": inputs["target_customers"],
    }
    if rejection_feedback:
        extras["rejected_plan_feedback"] = rejection_feedback
    request = BusinessRequest(
        request_id=request_id,
        goal=form.goal.strip() or "Strategic assessment",
        company_profile=profile,
        business_context=BusinessContext(**context),
        extras=extras,
    )
    return request, inputs


def draft_plan(request: BusinessRequest, allowed_workers: list[WorkerType]) -> ResearchPlan:
    """The planner's plan, kept to the allowed workers. Falls back to one task per worker."""
    try:
        from edrak.orchestration.planner import LlmPlanner

        full = LlmPlanner().plan(request)
        tasks = [t for t in full.tasks if t.worker in allowed_workers]
        if tasks:
            return ResearchPlan(request_id=request.request_id, tasks=tasks, rationale=full.rationale)
    except Exception as exc:  # noqa: BLE001 - the deterministic plan below still lets the user proceed
        logger.warning("Planner failed, using the standard plan: %s", exc)

    focus = ", ".join(request.business_context.focus_areas) or "the key signals for this decision"
    goals = {
        WorkerType.INTERNAL_INTELLIGENCE: ("What do our own documents say about this?",
                                           "Read internal documents for capabilities, constraints and prior decisions."),
        WorkerType.COMPETITOR_INTELLIGENCE: ("What are the competitors doing?",
                                             "Compare competitors' offerings, pricing and positioning from public sources."),
        WorkerType.MARKET_INTELLIGENCE: ("What is happening in this market?",
                                         "Summarise market trends, demand signals and regulation from news and open data."),
        WorkerType.CUSTOMER_TRENDS: ("What do customers say and search for?",
                                     "Read reviews, social posts and search interest for demand and complaints."),
    }
    from edrak.metrics.planning import requirements_for
    ctx = request.business_context
    competitors = [c.name for c in ctx.competitors] or list(ctx.targets)
    tasks = [
        ResearchTask(
            parent_request_id=request.request_id,
            worker=w,
            goal=goals[w][0] + " " + request.goal,
            focus=f"{goals[w][1]} Focus on {focus}.",
            company_profile=request.company_profile,
            business_context=request.business_context,
            requirements=requirements_for(
                w.value, ctx.use_case.value, request.company_profile.name,
                competitors, list(ctx.markets), ctx.offering or "",
            ),
        )
        for w in allowed_workers
    ]
    return ResearchPlan(
        request_id=request.request_id,
        tasks=tasks,
        rationale=f"Each of the {len(tasks)} workers investigates its own angle in parallel; verification then checks what they found.",
    )


def estimate_minutes(plan: ResearchPlan) -> int:
    """Rough wall time: workers run in parallel, then verification and synthesis."""
    return 6 + 2 * len({t.worker for t in plan.tasks})


def discover_for(company: dict[str, Any], markets: list[str], offering: Optional[str]) -> list[dict[str, Any]]:
    """Competitors found on the web for an analysis that named none (blocking; run in a thread)."""
    from edrak.agents.competitor_intelligence.discovery import discover_competitors

    found = discover_competitors(
        company=company.get("name") or "",
        description=company.get("description") or None,
        offerings=[*(company.get("offerings") or []), *([offering] if offering else [])],
        industry=industry_text(company) or None,
        markets=markets,
        target_customers=company.get("target_customers") or None,
        exclude=company.get("aliases") or [],
        limit=4,
    )
    return [
        {
            "name": c["name"],
            "entity_id": None,
            "website": c.get("website"),
            "social_accounts": [{"platform": l["platform"], "url": l["url"]} for l in c.get("links", [])],
            "discovered_by": "agent",
            "discovery_reason": c.get("reason"),
            "discovery_confidence": c.get("confidence"),
            "links": c.get("links", []),
        }
        for c in found
    ]
