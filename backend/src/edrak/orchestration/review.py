"""Checkpoint 2: a person reviews what the Supervisor and verification concluded.

After verification the run stops (a LangGraph interrupt, with the state checkpointed) and shows
the person:

  * the verification decision and its summary,
  * how many findings were verified and how many are weak,
  * the information gaps and the conflicts,
  * the re-plan the Supervisor proposes, as editable tasks (only when re-planning is possible).

The person answers with one of:

  continue   go on to synthesis and the brief with what was found;
  replan     send workers out again, with the proposed tasks or tasks the person edited;
  stop       end the run now; the brief is written from what was found, marked partial.

The run resumes from the checkpoint with `Command(resume={...})`, also after a server restart.
A monitor whose plans are auto-approved also skips this checkpoint when verification passed.
"""

from __future__ import annotations

from typing import Any

from langgraph.types import interrupt

from ..contracts import ResearchTask, WorkerType
from ..contracts.verification import FindingCheckStatus, VerificationStatus
from ..core.config import settings
from .nodes import _targeted_tasks
from .review_notes import readable_missing
from .state import OrchestrationState

DECISIONS = ("continue", "replan", "stop")
# A person may ask for more rounds than the automatic limit, but not without end.
MAX_HUMAN_REPLANS = 3


def review_payload(state: OrchestrationState) -> dict[str, Any]:
    """What the person sees at the checkpoint. Plain JSON."""
    decision = state.get("verification")
    result = state.get("verification_result")
    verdicts = list(getattr(result, "findings", None) or [])
    verified = sum(1 for v in verdicts if v.verification_status is FindingCheckStatus.VERIFIED)
    summary = getattr(result, "control_summary", None)
    replans = state.get("replan_count") or 0
    proposed: list[dict[str, Any]] = []
    reasons: dict[str, list[str]] = {}
    targeted = _targeted_tasks(state) if replans < MAX_HUMAN_REPLANS else None
    if targeted:
        tasks, reasons = targeted
        proposed = [
            {"task_id": t.task_id, "worker": t.worker.value, "goal": t.goal, "focus": t.focus}
            for t in tasks
        ]
    elif decision is not None and decision.targeted_actions and replans < MAX_HUMAN_REPLANS:
        plan = state.get("plan")
        by_worker = {t.worker: t for t in (plan.tasks if plan else [])}
        for action in decision.targeted_actions:
            task = by_worker.get(action.worker)
            if task is not None and task.task_id not in {p["task_id"] for p in proposed}:
                proposed.append({
                    "task_id": task.task_id,
                    "worker": task.worker.value,
                    "goal": f"{task.goal} {action.reason}",
                    "focus": task.focus,
                })
    missing_metrics = []
    for wr in state.get("results") or []:
        required = {(r.get("metric_id"), str(r.get("entity", "")).lower()): r.get("required", True)
                    for r in wr.metadata.get("requirements") or []}
        for o in wr.metadata.get("requirement_outcomes") or []:
            if o.get("status") == "gap" and required.get((o.get("metric_id"), str(o.get("entity", "")).lower()), True):
                missing_metrics.append({"worker": wr.worker.value, "metric_id": o.get("metric_id"),
                                        "entity": o.get("entity"), "reason": o.get("reason")})
    status = decision.status.value if decision is not None else "cannot_complete"
    recommended = "continue"
    if status in ("replan_required", "retry_required") and proposed and replans < settings.MAX_REPLANS:
        recommended = "replan"
    elif status == "cannot_complete" and verified == 0:
        recommended = "replan" if proposed else "stop"

    # Extract company strategic goals for impact matching
    req = state.get("request")
    company_goals = []
    if req and getattr(req, "company_profile", None):
        company_goals = [str(g).lower() for g in (getattr(req.company_profile, "goals", None) or [])]
        if not company_goals and getattr(req.company_profile, "notes", None):
            company_goals = [req.company_profile.notes.lower()]

    verdict_by_id = {v.finding_id: v for v in verdicts}
    evidence_by_id = {ev.evidence_id: ev for wr in (state.get("results") or []) for ev in wr.evidence}

    finding_cards = []
    for wr in state.get("results") or []:
        w_val = getattr(wr.worker, "value", str(wr.worker))
        for f in wr.findings:
            v = verdict_by_id.get(f.finding_id)
            v_status = v.verification_status.value if v else "unverified"

            ev_items = []
            for ref in f.evidence_refs:
                ev = evidence_by_id.get(ref.evidence_id)
                if ev:
                    pub = ev.metadata.get("published_at") or ev.metadata.get("date") or ev.metadata.get("last_updated") or ""
                    ev_items.append({
                        "source_url": ev.source_url or "",
                        "source_title": ev.source_title or "",
                        "published_at": str(pub),
                        "excerpt": ev.excerpt or ev.extracted_fact or "",
                        "verification_status": v_status,
                    })

            stmt_lower = f.statement.lower()
            cat = getattr(f.category, "value", str(f.category))
            impact = "medium"
            if company_goals and any(any(word in stmt_lower for word in g.split() if len(word) > 4) for g in company_goals):
                impact = "high"
            elif cat in ("opportunity", "risk", "pricing_packaging", "strength"):
                impact = "high"
            elif cat in ("other", "gap"):
                impact = "low"

            why_it_matters = ""
            if cat and cat != "other":
                why_it_matters = f"Category: {cat.replace('_', ' ').capitalize()}"
            if f.limitations:
                why_it_matters = (why_it_matters + f" · Caveat: {f.limitations[0]}") if why_it_matters else f.limitations[0]
            if not why_it_matters:
                why_it_matters = "Directly informs strategic positioning and competitive response."

            finding_cards.append({
                "finding_id": f.finding_id,
                "claim": f.statement,
                "worker": w_val,
                "why_it_matters": why_it_matters,
                "strategic_impact": impact,
                "verification_status": v_status,
                "evidence": ev_items,
            })

    return {
        "verification_status": status,
        "summary": decision.summary if decision is not None else "Verification did not run.",
        "findings_total": len(verdicts),
        "findings_verified": verified,
        "findings_weak": len(verdicts) - verified,
        "missing_information": list(getattr(summary, "missing_information", []) or [])[:20],
        # The same notes, grouped by claim and written for the person reviewing.
        "missing_notes": readable_missing(
            verdicts,
            state.get("results") or [],
            list(getattr(summary, "missing_information", []) or []),
        ),
        "conflicts": list(getattr(summary, "conflicts", []) or [])[:20],
        "failures": list(getattr(summary, "failures", []) or [])[:20],
        "missing_metrics": missing_metrics[:30],
        "proposed_tasks": proposed,
        "replan_reasons": reasons,
        "replans_done": replans,
        "can_replan": replans < MAX_HUMAN_REPLANS,
        "recommended": recommended,
        "findings": finding_cards,
    }


def _auto_decision(state: OrchestrationState) -> dict[str, Any] | None:
    """Monitor runs with auto-approval skip the checkpoint when verification passed."""
    request = state.get("request")
    decision = state.get("verification")
    extras = request.get("extras", {}) if isinstance(request, dict) else getattr(request, "extras", {})
    if not isinstance(extras, dict) or not extras.get("auto_review"):
        return None
    status = decision.get("status") if isinstance(decision, dict) else getattr(decision, "status", None)
    if getattr(status, "value", status) == VerificationStatus.VERIFIED.value:
        return {"decision": "continue", "auto": True}
    return None


def _tasks_from(edits: list[dict[str, Any]], state: OrchestrationState) -> list[ResearchTask]:
    """The person's edited tasks, as ResearchTasks of the current plan with a raised attempt."""
    plan = state.get("plan")
    if plan is None:
        return []
    by_id = {t.task_id: t for t in plan.tasks}
    by_worker = {t.worker: t for t in plan.tasks}
    tasks: list[ResearchTask] = []
    for edit in edits:
        base = by_id.get(str(edit.get("task_id") or ""))
        if base is None:
            try:
                base = by_worker.get(WorkerType(edit.get("worker")))
            except ValueError:
                base = None
        if base is None or base.worker in {t.worker for t in tasks}:
            continue
        goal = str(edit.get("goal") or base.goal).strip() or base.goal
        focus = str(edit.get("focus") or base.focus).strip() or base.focus
        tasks.append(base.model_copy(update={"goal": goal, "focus": focus, "attempt": base.attempt + 1}))
    return tasks


def human_review_node(state: OrchestrationState) -> OrchestrationState:
    """Pause for the person's decision, then record it for the router."""
    print("\n[orchestrator] NODE: human_review")
    answer = _auto_decision(state)
    if answer is None:
        answer = interrupt(review_payload(state))
    if not isinstance(answer, dict):
        answer = {"decision": str(answer)}
    choice = answer.get("decision") if answer.get("decision") in DECISIONS else "continue"
    update: dict[str, Any] = {"review_decision": choice, "review_note": answer.get("note")}
    if choice == "replan":
        edited = _tasks_from(list(answer.get("tasks") or []), state)
        if edited:
            # The person chose the tasks: dispatch exactly these, without the replan node.
            update["replan_tasks"] = edited
            update["replan_count"] = (state.get("replan_count") or 0) + 1
            update["human_tasks"] = True
        else:
            update["human_tasks"] = False
    return update


def route_after_review(state: OrchestrationState) -> Any:
    """continue -> synthesis (or finalize when nothing was verified); replan; stop -> finalize."""
    from .routing import route_from_plan

    choice = state.get("review_decision") or "continue"
    if choice == "stop":
        return "finalize"
    if choice == "replan":
        if state.get("human_tasks"):
            return route_from_plan(state)
        return "replan"
    decision = state.get("verification")
    result = state.get("verification_result")
    verified = any(
        v.verification_status is FindingCheckStatus.VERIFIED for v in (getattr(result, "findings", None) or [])
    )
    if decision is not None and decision.status is VerificationStatus.CANNOT_COMPLETE and not verified:
        return "finalize"
    return "cross_signal"
