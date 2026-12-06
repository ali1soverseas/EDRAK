"""All /api routes."""

from __future__ import annotations

from fastapi import APIRouter

from edrak.api.routers import (
    action_plans,
    analyses,
    auth,
    briefs,
    cards,
    chat,
    company,
    company_research,
    competitor_kb,
    data_sources,
    documents,
    entities,
    evaluation,
    langfuse_eval,
    monitors,
    profile_import,
    runs,
    usage,
    workspace,
)

router = APIRouter(prefix="/api")
for module in (
    auth,
    company,
    profile_import,
    company_research,
    data_sources,
    documents,
    entities,
    analyses,
    runs,
    briefs,
    cards,
    action_plans,
    monitors,
    workspace,
    chat,
    evaluation,
    langfuse_eval,
    competitor_kb,
    usage,
):
    router.include_router(module.router)
