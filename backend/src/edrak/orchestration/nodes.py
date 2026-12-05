from __future__ import annotations

import contextlib
import io
import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..core.observability import agent_scope
from ..contracts import (
    BusinessRequest,
    OrchestrationResult,
    ResearchTask,
    RunStatus,
    WorkerRegistry,
    WorkerResult,
    WorkerStatus,
)
from ..contracts.CrossSignal import CrossSignalOutput
from ..contracts.DecisionAnalysis import (
    DecisionAnalysisInput,
)
from ..contracts.verification import VerificationDecision, VerificationStatus
from ..contracts.worker import WorkerNotRegisteredError
from ..core.action_log import log_action
from ..DecisionAnalysis.service import run_decision_analysis
from .artifacts import (
    _include_customer_trends_result,
    _safe_artifact_component,
    save_task_artifacts,
)
from .planner import LlmPlanner, PlanningError
from .state import RESET, OrchestrationState

logger = logging.getLogger(__name__)

def _artifact_root() -> Path:
    from ..core.config import settings

    artifacts = settings.ARTIFACTS_PATH
    return artifacts if artifacts.is_absolute() else settings.BASE_DIR / artifacts


def _worker_artifact_dir(task: ResearchTask) -> Path:
    request_id = _safe_artifact_component(task.parent_request_id)
    task_id = _safe_artifact_component(task.task_id)
    root = _artifact_root()
    return root / "runs" / request_id / task.worker.value / f"{task_id}.a{task.attempt}"


def _write_json_artifact(directory: Path, name: str, payload: dict[str, Any]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.json"
    if name == "output":
        payload = _include_customer_trends_result(path, payload)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _save_stage_artifact(request_id: str, stage: str, name: str, payload: dict[str, Any]) -> None:
    directory = (
        _artifact_root()
        / "runs"
        / _safe_artifact_component(request_id)
        / "stages"
        / stage
    )
    _write_json_artifact(directory, name, payload)


def _try_save_stage_artifact(
    request_id: str, stage: str, name: str, payload: dict[str, Any]
) -> None:
    try:
        _save_stage_artifact(request_id, stage, name, payload)
    except (OSError, TypeError, ValueError):
        logger.exception("Could not save %s artifact for request %s", stage, request_id)


def _save_worker_artifact(task: ResearchTask, name: str, payload: dict[str, Any]) -> None:
    try:
        _write_json_artifact(_worker_artifact_dir(task), name, payload)
    except (OSError, TypeError, ValueError):
        logger.exception("Could not save worker artifact for task %s", task.task_id)


def _metric_context(state: OrchestrationState) -> dict[str, Any]:
    """Which figures exist (by name and status, never their values) and which required ones are missing."""
    seen: dict[tuple[str, str], str] = {}
    gaps: list[str] = []
    for wr in state.get("results") or []:
        for m in wr.metadata.get("metrics") or []:
            if m.get("metric_id") and m.get("status") in ("verified", "thin", "conflict"):
                seen[(m["metric_id"], m.get("entity", ""))] = m["status"]
        required = {(r.get("metric_id"), str(r.get("entity", "")).lower()): r.get("required", True) for r in wr.metadata.get("requirements") or []}
        for o in wr.metadata.get("requirement_outcomes") or []:
            if o.get("status") == "gap" and required.get((o.get("metric_id"), str(o.get("entity", "")).lower()), True):
                gaps.append(f"{o.get('metric_id')} for {o.get('entity')}: {str(o.get('reason') or 'not_found').replace('_', ' ')}")
    return {"metric_context": [{"metric_id": k[0], "entity": k[1], "status": v} for k, v in seen.items()], "blocking_gaps": gaps}


def make_decision_analysis_node():
    """
    Create the orchestrator's Decision Analysis node.

    Expected input:
        state["request"]
        state["cross_signal"]

    Output:
        state["decision_analysis"]
    """
    print("\n[orchestrator] NODE: decision_analysis")
    async def decision_analysis_node(
        state: OrchestrationState,
    ) -> dict[str, Any]:
        raw_cross_signal = state.get("cross_signal")
        request = state.get("request")
        request_id = request.request_id if request is not None else "unknown-request"
        stage_input = {
            "request": request.model_dump(mode="json") if request is not None else None,
            "cross_signal": (
                raw_cross_signal.model_dump(mode="json")
                if hasattr(raw_cross_signal, "model_dump")
                else raw_cross_signal
            ),
            "decision_preference": state.get("decision_preference") or {"status": "none"},
            **_metric_context(state),
        }
        _try_save_stage_artifact(request_id, "decision_analysis", "input", stage_input)
    
        if not raw_cross_signal:
            message = (
                "Decision Analysis skipped: Cross-Signal output "
                "is missing."
            )

            logger.warning(message)
            _try_save_stage_artifact(
                request_id,
                "decision_analysis",
                "output",
                {"status": "skipped", "error": message, "decision_analysis": None},
            )

            return {
                "decision_analysis": None,
                "error": message,
            }

        if request is None:
            message = (
                "Decision Analysis skipped: business request "
                "is missing."
            )

            logger.error(message)
            _try_save_stage_artifact(
                request_id,
                "decision_analysis",
                "output",
                {"status": "skipped", "error": message, "decision_analysis": None},
            )

            return {
                "decision_analysis": None,
                "error": message,
            }

        decision_input: DecisionAnalysisInput | None = None
        try:
            if isinstance(raw_cross_signal, CrossSignalOutput):
                cross_signal = raw_cross_signal
            else:
                cross_signal = CrossSignalOutput.model_validate(
                    raw_cross_signal
                )

            if cross_signal.status.lower() != "completed":
                raise ValueError(
                    "Cross-Signal did not complete successfully. "
                    f"Received status: {cross_signal.status!r}"
                )

            decision_input = DecisionAnalysisInput(
                research_run_id=cross_signal.research_run_id,
                business_request=request,
                cross_signal=cross_signal,
                metadata={
                    "source_stage": "cross_signal",
                    "orchestrator_stage": "decision_analysis",
                    "decision_preference": state.get("decision_preference") or {"status": "none"},
                    **_metric_context(state),
                },
            )
            print(
                f"  [decision_analysis] running for run_id={decision_input.research_run_id}"
            )
            result = await run_decision_analysis(
                decision_input=decision_input
            )

            dumped_result = result.model_dump(mode="json")
            _try_save_stage_artifact(
                request_id,
                "decision_analysis",
                "input",
                decision_input.model_dump(mode="json"),
            )
            _try_save_stage_artifact(
                request_id,
                "decision_analysis",
                "output",
                {"status": "completed", "decision_analysis": dumped_result},
            )

            logger.info(
                "Decision Analysis finished for run %s with status %s",
                result.research_run_id,
                result.status.value,
            )

            return {
                "decision_analysis": dumped_result,
            }

        except Exception as exc:
            logger.exception(
                "Decision Analysis failed."
            )
            message = f"Decision Analysis failed: {type(exc).__name__}: {exc}"
            _try_save_stage_artifact(
                request_id,
                "decision_analysis",
                "output",
                {"status": "failed", "error": message, "decision_analysis": None},
            )

            return {
                "decision_analysis": None,
                "error": message,
            }

    return decision_analysis_node


def plan_node(state: OrchestrationState) -> OrchestrationState:
    print("\n[orchestrator] NODE: plan")
    # A plan that arrives with the request is the one a person reviewed and approved. Run that
    # one. Planning again would run different workers than the ones approved, ignore the
    # sources they allowed, and cost another model call.
    if state.get("plan") is not None:
        return state
    request: BusinessRequest = state["request"]
    plan = LlmPlanner().plan(request)
    return {**state, "plan": plan}


def run_task(task: ResearchTask, registry: WorkerRegistry) -> WorkerResult:
    """Run one task and always come back with a valid WorkerResult.

    Never raises. Every failure mode becomes a FAILED result for this task
    alone, so one broken worker cannot discard the other workers' findings.
    """
    try:
        worker = registry.get(task.worker)
        result = WorkerResult.model_validate(worker.run(task))
    except WorkerNotRegisteredError as exc:
        result = _failed(task, str(exc))
    except ValidationError as exc:
        result = _failed(task, f"worker returned an invalid WorkerResult: {exc}")
    # A worker is third-party code. Any failure is contained, not propagated.
    except Exception as exc:  # noqa: BLE001
        result = _failed(task, f"worker raised {type(exc).__name__}: {exc}")

    save_task_artifacts(task, result)
    # Numbers are the metrics agent's job (metrics_node): it reads what every worker saved,
    # hunts for what is missing and checks the checklist. A worker is never re-run for a figure.
    return result


def make_dispatch_worker(
    registry: WorkerRegistry,
) -> Callable[[dict], dict]:
    """Build the ``Send`` target that runs one task.

    Workers run concurrently, so this function reads only its own payload and
    returns a partial state update. It records artifacts for this task only and
    does not receive the full state, keeping tasks isolated from one another.
    """

    def dispatch_worker(payload: dict) -> dict:
        task = payload["task"]
        worker_name = task.worker.value if hasattr(task.worker, "value") else str(task.worker)
        # Propagate ambient agent identity and request ID to Langfuse observability
        try:
            from edrak.core.observability import set_current_agent, set_current_session_id
            set_current_agent(worker_name)
            if hasattr(task, "parent_request_id") and task.parent_request_id:
                set_current_session_id(task.parent_request_id)
        except Exception:
            pass

        print(f"\n[{task.worker.value}] NODE: dispatch")
        try:
            _save_worker_artifact(task, "input", task.model_dump(mode="json"))
        except (OSError, TypeError, ValueError):
            logger.exception("Could not save worker input artifact for task %s", task.task_id)
        # Same short names as the model calls: agent:competitor, agent:market, agent:internal.
        with agent_scope(worker_name.removesuffix("_intelligence")):
            result = run_task(task, registry)
        try:
            _save_worker_artifact(task, "output", result.model_dump(mode="json"))
        except (OSError, TypeError, ValueError):
            logger.exception("Could not save worker output artifact for task %s", task.task_id)
        return {"results": [result], "outcomes": [result.to_outcome()]}

    return dispatch_worker


def _failed(task: ResearchTask, detail: str) -> WorkerResult:
    return WorkerResult(
        task_id=task.task_id,
        worker=task.worker,
        status=WorkerStatus.FAILED,
        attempt=task.attempt,
        error=detail,
    )


def metrics_node(state: OrchestrationState) -> OrchestrationState:
    """The metrics agent: every figure the planner asked for, found, hunted or marked a gap with a reason.

    Runs after verification so checkpoint 2 can show conflicts.
    """
    from ..core.config import settings

    if not settings.METRICS_GATHERING_ENABLED:
        print("\n[metrics] skipped: METRICS_GATHERING_ENABLED is off")
        return state
    print("\n[metrics] NODE: metrics agent")
    from ..agents.metrics import run as run_metrics_agent
    from ..metrics.planning import requirements_for

    results = list(state.get("results") or [])
    plan = state.get("plan")
    raw_tasks = list(plan.tasks) if plan else []
    req = state["request"]
    ctx = req.business_context
    comps = [c.name for c in ctx.competitors] or list(ctx.targets)
    tasks = []
    for t in raw_tasks:
        if not t.requirements:
            t = t.model_copy(update={"requirements": requirements_for(
                t.worker.value if hasattr(t.worker, "value") else str(t.worker),
                ctx.use_case.value if hasattr(ctx.use_case, "value") else str(ctx.use_case),
                req.company_profile.name,
                comps,
                list(ctx.markets),
                ctx.offering or "",
            )})
        tasks.append(t)
    try:
        fixed, conflicts = run_metrics_agent(req, tasks, results)
    except Exception as exc:  # noqa: BLE001 - the brief still renders gap cards without figures
        logger.warning("Metrics agent failed: %s", exc)
        return state
    update: dict[str, Any] = {"results": fixed}
    vr = state.get("verification_result")
    if vr is not None and conflicts:
        cs = vr.control_summary
        merged = list(dict.fromkeys([*cs.conflicts, *conflicts]))
        update["verification_result"] = vr.model_copy(update={"control_summary": cs.model_copy(update={"conflicts": merged})})
    return update


def verification_gate_node(state: OrchestrationState) -> OrchestrationState:
    print("\n[verification] NODE: verify")
    from ..contracts.verification import VerificationInput
    from ..verification.graph import run as run_verification

    request = state["request"]
    request_id = request.request_id
    verification_input = VerificationInput(
        request=request,
        agent_outputs=state.get("results") or [],
    )
    _try_save_stage_artifact(
        request_id,
        "verification",
        "input",
        verification_input.model_dump(mode="json"),
    )
    buffer = io.StringIO()
    try:
        with contextlib.redirect_stdout(buffer):
            result = run_verification(verification_input)
    except Exception as exc:  # noqa: BLE001 - never crash the pipeline here
        # CANNOT_COMPLETE, not REPLAN_REQUIRED: the latter must name targeted actions, and nothing
        # here can. The person at the review checkpoint decides whether to re-plan.
        update = {
            **state,
            "verification": VerificationDecision(
                status=VerificationStatus.CANNOT_COMPLETE,
                summary=f"verification stage raised {type(exc).__name__}: {exc}",
            ),
        }
        _try_save_stage_artifact(
            request_id,
            "verification",
            "output",
            {
                "status": "failed",
                "error": f"{type(exc).__name__}: {exc}",
                "decision": update["verification"].model_dump(mode="json"),
                "verification_result": None,
            },
        )
        return update
    finally:
        captured = buffer.getvalue()

    if captured.strip():
        log_action("verification", captured)

    _try_save_stage_artifact(
        request_id,
        "verification",
        "output",
        {
            "status": "completed",
            "decision": result.decision.model_dump(mode="json"),
            "verification_result": result.model_dump(mode="json"),
        },
    )
    print(
        f"  [verification] {result.decision.status.value} "
        f"({len(result.findings)} findings assessed) "
        f"-> artifacts/logs/verification.log"
    )

    return {
        **state,
        "verification": result.decision,
        "verification_result": result,
    }


async def cross_signal_node(state: OrchestrationState) -> OrchestrationState:
    print("\n[cross_signal] NODE: cross_signal")
    from ..contracts.CrossSignal import build_cross_signal_input
    from ..contracts.verification import FindingCheckStatus, VerificationResult
    from ..CrossSignal.graph import run_cross_signal

    request = state.get("request")
    request_id = request.request_id if request is not None else "unknown-request"
    raw = state.get("verification_result")
    _try_save_stage_artifact(
        request_id,
        "cross_signal",
        "input",
        {
            "request": request.model_dump(mode="json") if request is not None else None,
            "verification_result": (
                raw.model_dump(mode="json") if hasattr(raw, "model_dump") else raw
            ),
        },
    )
    if raw is None:
        print("  [cross_signal] skipped: no verification result")
        _try_save_stage_artifact(
            request_id,
            "cross_signal",
            "output",
            {"status": "skipped", "error": "no verification result", "cross_signal": None},
        )
        return {**state, "cross_signal": None}

    try:
        payload = (
            raw
            if isinstance(raw, VerificationResult)
            else VerificationResult.model_validate(raw)
        )
        # The contract builder rejects a payload that still contains
        # insufficient findings. Keep the verified run, drop the rest.
        verified_only = payload.model_copy(
            update={
                "findings": [
                    item
                    for item in payload.findings
                    if item.verification_status is FindingCheckStatus.VERIFIED
                ]
            }
        )
        cs_input = build_cross_signal_input(verified_only, state["request"])
        _try_save_stage_artifact(
            request_id,
            "cross_signal",
            "input",
            cs_input.model_dump(mode="json"),
        )
        output = await run_cross_signal(cs_input)
    except Exception as exc:  # noqa: BLE001 - never crash the pipeline here
        print(f"  [cross_signal] failed: {type(exc).__name__}: {exc}")
        _try_save_stage_artifact(
            request_id,
            "cross_signal",
            "output",
            {
                "status": "failed",
                "error": f"{type(exc).__name__}: {exc}",
                "cross_signal": None,
            },
        )
        return {**state, "cross_signal": None}

    dumped = output.model_dump(mode="json")
    _try_save_stage_artifact(
        request_id,
        "cross_signal",
        "output",
        {"status": "completed", "cross_signal": dumped},
    )
    print("\n" + "=" * 72)
    print("[cross_signal] OUTPUT")
    print("=" * 72)
    print(json.dumps(dumped, indent=2, default=str))
    print(
        f"  [cross_signal] {dumped.get('status', 'unknown')} "
        f"({len(dumped.get('signals') or [])} signals)"
    )
    return {**state, "cross_signal": dumped}


def exhausted_node(state: OrchestrationState) -> OrchestrationState:
    print("\n[orchestrator] NODE: exhausted")
    return {
        **state,
        "error": "orchestration retry/replan limits exhausted; "
        "finalizing with partial results",
    }


def finalize_node(state: OrchestrationState) -> OrchestrationState:
    print("\n[orchestrator] NODE: finalize")
    request: BusinessRequest = state["request"]
    plan = state.get("plan")
    results = state.get("results") or []
    error = state.get("error")
    decision_analysis = state.get("decision_analysis")

    any_failed = any(
        r.status is WorkerStatus.FAILED
        for r in results
    )

    decision_analysis_failed = (
        decision_analysis is None
        and bool(state.get("cross_signal"))
    )

    overall_status = (
        RunStatus.PARTIAL
        if any_failed or error or decision_analysis_failed
        else RunStatus.COMPLETED
    )

    result = OrchestrationResult(
        request_id=request.request_id,
        status=overall_status,
        plan=plan,
        results=results,
        cross_signal=state.get("cross_signal"),
        decision_analysis=decision_analysis,
        error=(
            error
            or (
                state.get("error")
                if decision_analysis_failed
                else None
            )
        ),
    )

    return {
        **state,
        "status": overall_status.value,
        "orchestration_result": result,
    }

def _targeted_tasks(
    state: OrchestrationState,
) -> tuple[list[ResearchTask], dict[str, list[str]]] | None:
    """Re-task only the workers whose findings verification found contradictory.

    Returns the amended tasks and the reasons per worker, or None when no worker
    can be identified, which sends the caller back to a full replan.

    The task keeps its original ``task_id`` on purpose. ``merge_by_task_id``
    replaces a result when the same task id comes back, so re-dispatching these
    tasks overwrites exactly these workers' results and leaves every other
    worker's findings in place.
    """
    raw = state.get("verification_result")
    if raw is None:
        return None

    findings = getattr(raw, "findings", None)
    if findings is None and isinstance(raw, dict):
        findings = raw.get("findings")
    if not findings:
        return None

    reasons: dict[str, list[str]] = {}
    for verdict in findings:
        contradictions = (
            verdict.get("contradictions")
            if isinstance(verdict, dict)
            else getattr(verdict, "contradictions", None)
        )
        worker = (
            verdict.get("worker")
            if isinstance(verdict, dict)
            else getattr(verdict, "worker", None)
        )
        if not contradictions or worker is None:
            continue
        key = getattr(worker, "value", worker)
        bucket = reasons.setdefault(str(key), [])
        for item in contradictions:
            text = str(item).strip()
            if text and text not in bucket:
                bucket.append(text)

    if not reasons:
        return None

    plan = state.get("plan")
    if plan is None:
        return None

    amended: list[ResearchTask] = []
    for task in plan.tasks:
        worker_key = getattr(task.worker, "value", task.worker)
        wanted = reasons.get(str(worker_key))
        if not wanted:
            continue
        amended.append(
            task.model_copy(
                update={
                    "goal": _amended_goal(task, wanted),
                    "focus": _amended_focus(task, wanted),
                    "attempt": task.attempt + 1,
                }
            )
        )

    return (amended, reasons) if amended else None


def _amended_goal(task: ResearchTask, reasons: list[str]) -> str:
    detail = "; ".join(reasons)
    return (
        f"{task.goal} Re-check the conflicting evidence for this assignment: {detail}."
    )


def _amended_focus(task: ResearchTask, reasons: list[str]) -> str:
    detail = "; ".join(reasons)
    return f"{task.focus} Resolve the contradiction first: {detail}."


def replan_node(state: OrchestrationState) -> OrchestrationState:
    print("\n[orchestrator] NODE: replan")
    request: BusinessRequest = state["request"]
    replan_count = (state.get("replan_count") or 0) + 1

    targeted = _targeted_tasks(state)
    if targeted is not None:
        tasks, reasons = targeted
        plan = state["plan"]
        print(
            f"  targeted replan {replan_count}: re-dispatching "
            f"{len(tasks)} of {len(plan.tasks)} worker(s): "
            + ", ".join(str(getattr(t.worker, "value", t.worker)) for t in tasks)
        )
        for worker, items in reasons.items():
            print(f"    {worker}: {len(items)} contradiction(s) to resolve")
        # The plan is left intact on purpose. Its tasks keep their original ids,
        # so merge_by_task_id swaps in these results and the results of the
        # workers that were not re-run stay valid against the plan.
        return {
            **state,
            "replan_tasks": tasks,
            "replan_count": replan_count,
        }

    # No worker could be identified, which happens when the verification stage
    # itself raised and set REPLAN_REQUIRED without any findings. Re-plan from
    # the request as before, otherwise there would be nothing to dispatch.
    print("  no conflicting worker identified: replanning the whole request")
    plan = LlmPlanner().plan(request)
    return {
        **state,
        "plan": plan,
        "replan_tasks": None,
        "replan_count": replan_count,
        "results": RESET,
        "outcomes": RESET,
    }


__all__ = [
    "PlanningError",
    "cross_signal_node",
    "exhausted_node",
    "finalize_node",
    "make_dispatch_worker",
    "plan_node",
    "replan_node",
    "run_task",
    "verification_gate_node",
]