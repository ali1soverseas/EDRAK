"""Run execution and lifecycle for EDRAK analyses.

A run executes in memory (an asyncio task driving the orchestration graph) and streams to the run
screen over SSE. Everything the screen shows is also written to the database as it happens:
task cards (research_tasks), the Supervisor log and worker activity (run_events), worker results
(worker_results, evidence, findings, ...), verification passes and the brief. A finished run, or
one opened after a restart, is rebuilt from those tables.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command
from pydantic import ValidationError

from edrak.api.brief_builder import build_brief
from edrak.core.llm import set_output_language
from edrak.api.schemas import RunEvent, RunEventCallout, RunTaskView, RunViewOut
from edrak.api.streaming import EventStream
from edrak.core.prompts import record_prompt_versions
from edrak.contracts import (
    BusinessContext,
    BusinessRequest,
    CompanyProfile,
    CompetitorRef,
    Conflict,
    ControlSummary,
    CrossSignal,
    CrossSignalInput,
    CrossSignalOutput,
    CrossSignalSummary,
    DecisionReadyContext,
    DecisionRelevance,
    Evidence,
    EvidenceQuality,
    EvidenceRef,
    EvidenceRelation,
    Finding,
    FindingCategory,
    FindingCheckStatus,
    FindingVerdict,
    OrchestrationResult,
    ResearchPlan,
    ResearchTask,
    RunStatus,
    SignalEvidence,
    SignalType,
    SocialAccount,
    SocialPlatform,
    SourceType,
    TargetedAction,
    TriggerType,
    Urgency,
    UseCase,
    VerificationDecision,
    VerificationInput,
    VerificationResult,
    VerificationStatus,
    WorkerOutcome,
    WorkerResult,
    WorkerStatus,
    WorkerType,
    build_cross_signal_input,
)
from edrak.contracts.metrics import (
    GapReason,
    MetricObservation,
    MetricRequirement,
    MetricScope,
    MetricStatus,
    OutcomeStatus,
    RequirementOutcome,
)
from edrak.core import action_log
from edrak.core.config import settings
from edrak.db.connection import get_db
from edrak.db.repositories import analyses as analyses_repo
from edrak.db.repositories import briefs as briefs_repo
from edrak.db.repositories import guardrails as guardrails_repo
from edrak.db.repositories import notifications as notifications_repo
from edrak.db.repositories import results as results_repo
from edrak.db.repositories import runs as runs_repo
from edrak.db.util import fetch_one, now_iso
from edrak.DecisionAnalysis.personalization import HISTORY_POOL, embed_texts, infer_preference, load_history, select_relevant
from edrak.evaluation_artifacts import EvaluationArtifactBundle
from edrak.guardrails.output import check_brief
from edrak.orchestration.graph import build_graph
from edrak.orchestration.registry import get_default_registry
from edrak.orchestration.stage_artifacts import save_stage_artifacts

logger = logging.getLogger(__name__)

PROMPT_VERSIONS_FILE = "prompt_versions.json"


def _planning_artifact_path(analysis_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", analysis_id):
        raise ValueError("invalid_analysis_id")
    repo_root = Path(__file__).resolve().parents[4]
    return repo_root / "artifacts" / "runs" / analysis_id / "orchestrator_planning.json"


def _verification_from_planning_artifact(path: Path, analysis_id: str) -> VerificationResult:
    try:
        artifact = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError("planning_artifact_not_found") from exc
    except json.JSONDecodeError as exc:
        raise ValueError("planning_artifact_invalid_json") from exc

    if not isinstance(artifact, dict) or artifact.get("request_id") != analysis_id:
        raise ValueError("planning_artifact_request_mismatch")

    events = artifact.get("trace_events")
    routing_event = next(
        (
            event
            for event in reversed(events)
            if isinstance(event, dict) and event.get("stage") == "post_verification_routing"
        ),
        None,
    ) if isinstance(events, list) else None
    if routing_event is None:
        raise ValueError("verification_routing_trace_not_found")
    if routing_event.get("selected_route") != "cross_signal":
        raise ValueError("cross_signal_not_selected_by_orchestrator")

    raw_verification = routing_event.get("verification_result")
    if not isinstance(raw_verification, dict):
        raise ValueError("verification_result_not_found")
    try:
        verification = VerificationResult.model_validate(raw_verification)
    except ValidationError as exc:
        raise ValueError("verification_result_invalid") from exc
    if verification.research_run_id != analysis_id:
        raise ValueError("verification_result_request_mismatch")
    return verification


def _checkpoint_serializer() -> JsonPlusSerializer:
    """Allow only EDRAK contract types required to restore orchestration state."""
    return JsonPlusSerializer(
        allowed_msgpack_modules=[
            BusinessContext,
            BusinessRequest,
            CompanyProfile,
            CompetitorRef,
            Conflict,
            ControlSummary,
            CrossSignal,
            CrossSignalInput,
            CrossSignalOutput,
            CrossSignalSummary,
            DecisionReadyContext,
            DecisionRelevance,
            Evidence,
            EvidenceQuality,
            EvidenceRef,
            EvidenceRelation,
            Finding,
            FindingCategory,
            FindingCheckStatus,
            FindingVerdict,
            GapReason,
            MetricObservation,
            MetricRequirement,
            MetricScope,
            MetricStatus,
            OrchestrationResult,
            OutcomeStatus,
            RequirementOutcome,
            ResearchPlan,
            ResearchTask,
            RunStatus,
            SignalEvidence,
            SignalType,
            SocialAccount,
            SocialPlatform,
            SourceType,
            TargetedAction,
            TriggerType,
            UseCase,
            Urgency,
            VerificationDecision,
            VerificationInput,
            VerificationResult,
            VerificationStatus,
            WorkerOutcome,
            WorkerResult,
            WorkerStatus,
            WorkerType,
        ]
    )


# The run screen calls task states queued/running/done/failed; the table calls them queued/working/finished/failed.
VIEW_TO_DB_STATE = {"queued": "queued", "running": "working", "done": "finished", "failed": "failed"}
DB_TO_VIEW_STATE = {v: k for k, v in VIEW_TO_DB_STATE.items()}


class ActiveRun:
    def __init__(self, run_view: RunViewOut, stream: EventStream) -> None:
        self.run_view = run_view
        self.stream = stream
        self.task: Optional[asyncio.Task[None]] = None
        # How many log lines a card had when its current round of work began, so progress
        # for a second pass is counted from that pass and not from the first.
        self.round_base: dict[str, int] = {}
        # Activity lines and card changes waiting to be written to the database.
        self.pending_lines: list[tuple[str, Optional[str], str, str]] = []  # (channel, task_id, actor, text)
        self.dirty_cards: set[str] = set()
        self.verification_dirty = False
        self.requested_by_id: Optional[str] = None
        self.workspace_id: Optional[str] = None
        self.pause_requested = False
        self.evaluation_bundle: Optional[EvaluationArtifactBundle] = None


class RunManager:
    """Owns the runs executing in this process."""

    _AGENT_TO_WORKER = {
        "competitor_intelligence": WorkerType.COMPETITOR_INTELLIGENCE,
        "market_intelligence": WorkerType.MARKET_INTELLIGENCE,
        "internal_intelligence": WorkerType.INTERNAL_INTELLIGENCE,
        "customer_trends": WorkerType.CUSTOMER_TRENDS,
    }
    _MAX_LOG_LINES = 300
    _FLUSH_SECONDS = 1.0

    def __init__(self) -> None:
        self._runs: dict[str, ActiveRun] = {}
        self._db_write_lock = asyncio.Lock()

    @asynccontextmanager
    async def _write_db(self) -> AsyncIterator[Any]:
        """Serialize this process's run writes; SQLite permits only one writer at a time."""
        async with self._db_write_lock, get_db() as db:
            yield db

    def get_stream(self, analysis_id: str) -> Optional[EventStream]:
        active = self._runs.get(analysis_id)
        return active.stream if active else None

    def is_active(self, analysis_id: str) -> bool:
        active = self._runs.get(analysis_id)
        return bool(active and active.task and not active.task.done())

    # ------------------------------------------------------------------ reading a run

    async def get_run_view(self, analysis_id: str, workspace_id: Optional[str] = None) -> Optional[RunViewOut]:
        active = self._runs.get(analysis_id)
        if active and (workspace_id is None or active.workspace_id in (None, workspace_id)):
            return active.run_view
        async with self._write_db() as db:
            return await self.view_from_db(db, analysis_id, workspace_id)

    async def view_from_db(self, db: Any, analysis_id: str, workspace_id: Optional[str]) -> Optional[RunViewOut]:
        request = await analyses_repo.get_request(db, analysis_id, workspace_id)
        run = await runs_repo.get_run(db, analysis_id)
        if not request or not run:
            return None
        plan = await fetch_one(
            db,
            "SELECT p.*, u.full_name AS approved_by_name FROM research_plans p LEFT JOIN users u ON u.id = p.approved_by WHERE p.plan_id = ?",
            (run["plan_id"],),
        ) or {}
        tasks = await analyses_repo.plan_tasks(db, run["plan_id"], enabled_only=True)
        events = await runs_repo.list_events(db, analysis_id)
        brief = await briefs_repo.get_brief_for_request(db, analysis_id)

        logs: dict[str, list[dict[str, str]]] = {}
        verification_log: list[dict[str, str]] = []
        supervisor: list[RunEvent] = []
        for e in events:
            if e["channel"] == "worker_feed" and e["task_id"]:
                logs.setdefault(e["task_id"], []).append({"at": e["occurred_at"], "text": e["message"]})
            elif e["channel"] == "verification_feed":
                verification_log.append({"at": e["occurred_at"], "text": e["message"]})
            else:
                supervisor.append(
                    RunEvent(
                        event_id=f"ev-{e['id']}",
                        at=e["occurred_at"],
                        source=e["actor"],
                        kind=runs_repo.DB_TO_VIEW_KIND.get(e["kind"], "info"),
                        message=e["message"],
                        callout=RunEventCallout(**e["callout"]) if e["callout"] else None,
                    )
                )
        approver = "auto-approved" if plan.get("auto_approved") else (plan.get("approved_by_name") or "")
        pending = await runs_repo.pending_review(db, analysis_id)
        paused_ms, paused_since = await runs_repo.review_pause(db, analysis_id)
        return RunViewOut(
            analysis_id=analysis_id,
            title=request["title"],
            use_case=UseCase(request["use_case"]),
            state=run["status"] if run["status"] != "queued" else "running",
            stage=run["current_stage"] if run["current_stage"] != "done" else "brief",
            approved_at=plan.get("approved_at") or run["created_at"],
            approved_by=approver,
            started_at=run["started_at"] or run["created_at"],
            finished_at=run["completed_at"],
            paused_ms=paused_ms,
            paused_since=paused_since,
            tasks=[
                RunTaskView(
                    task_id=t["task_id"],
                    worker=WorkerType(t["worker"]),
                    state=DB_TO_VIEW_STATE.get(t["state"], "queued"),
                    progress=t["progress"],
                    sources=t["sources"],
                    activity=t["status_line"] or "",
                    log=logs.get(t["task_id"], [])[-self._MAX_LOG_LINES:],
                    error=t["error"],
                )
                for t in tasks
            ],
            events=supervisor,
            verification=run["verification_state"],
            verification_activity=run["verification_activity"] or "",
            verification_progress=run["verification_progress"],
            verification_log=verification_log[-self._MAX_LOG_LINES:],
            brief_id=brief["id"] if brief else None,
            review={**pending["payload"], "review_id": pending["id"], "round": pending["round"]} if pending else None,
            notify_instead=bool(run.get("notify_instead")),
        )

    # ------------------------------------------------------------------ live activity

    def _apply_activity(self, active: ActiveRun, agent: str, message: str) -> None:
        """A worker did something: show it on its card now, not when it finishes.

        Runs on the event loop. Workers call from their own threads, so they reach this
        through `call_soon_threadsafe`.
        """
        text = next((line.strip() for line in message.splitlines() if line.strip()), "")
        if not text:
            return
        text = text if len(text) <= 240 else text[:239].rstrip() + "…"
        if agent == "verification":
            view = active.run_view
            if view.verification != "running" or text.startswith("[verification]"):
                return  # only live steps; the stage's captured printout is for the log file
            view.verification_activity = text
            view.verification_log.append({"at": now_iso(), "text": text})
            if len(view.verification_log) > self._MAX_LOG_LINES:
                del view.verification_log[: len(view.verification_log) - self._MAX_LOG_LINES]
            done = re.search(r"finding (\d+) of (\d+)", text)
            if done and int(done.group(2)) > 0:
                view.verification_progress = max(view.verification_progress, int(100 * (int(done.group(1)) - 1) / int(done.group(2))))
            active.pending_lines.append(("verification_feed", None, "verification", text))
            active.verification_dirty = True
            return
        worker = self._AGENT_TO_WORKER.get(agent)
        if worker is None:
            return
        for tv in active.run_view.tasks:
            if tv.worker != worker or tv.state not in ("queued", "running"):
                continue
            tv.state = "running"
            tv.activity = text
            tv.log.append({"at": now_iso(), "text": text})
            if len(tv.log) > self._MAX_LOG_LINES:
                del tv.log[: len(tv.log) - self._MAX_LOG_LINES]
            # Workers do not report a percentage, so progress rises with the number of steps
            # taken and levels off below 100. It only reaches 100 when the worker finishes.
            steps = len(tv.log) - active.round_base.get(tv.task_id, 0)
            estimate = 25 + int(67 * (1 - 0.93 ** max(steps, 0)))
            tv.progress = max(tv.progress, min(92, estimate))
            active.pending_lines.append(("worker_feed", tv.task_id, worker.value, text))
            active.dirty_cards.add(tv.task_id)
            active.stream.emit_nowait("task_update", tv.model_dump(mode="json"))

    def _restart_card(self, active: ActiveRun, tv: RunTaskView, text: str, now: str) -> None:
        """Put a finished card back to work for another pass, with progress counted afresh."""
        tv.state = "running"
        tv.progress = 30
        tv.error = None
        tv.activity = text
        tv.log.append({"at": now, "text": text})
        active.round_base[tv.task_id] = len(tv.log)
        active.pending_lines.append(("worker_feed", tv.task_id, tv.worker.value, text))
        active.dirty_cards.add(tv.task_id)

    async def _flush(self, active: ActiveRun) -> None:
        """Write buffered activity lines and changed cards."""
        lines, active.pending_lines = active.pending_lines, []
        cards, active.dirty_cards = active.dirty_cards, set()
        verification_dirty, active.verification_dirty = active.verification_dirty, False
        if not (lines or cards or verification_dirty):
            return
        request_id = active.run_view.analysis_id
        try:
            async with self._write_db() as db:
                for channel, task_id, actor, text in lines:
                    await runs_repo.add_event(
                        db, request_id, channel=channel, actor=actor, kind="progress", message=text,
                        task_id=task_id, commit=False,
                    )
                for tv in active.run_view.tasks:
                    if tv.task_id in cards:
                        await analyses_repo.update_task_fields(
                            db, tv.task_id, state=VIEW_TO_DB_STATE.get(tv.state, "queued"), progress=tv.progress,
                            sources=tv.sources, status_line=tv.activity[:500] or None, error=tv.error,
                        )
                view = active.run_view
                await runs_repo.update_run(
                    db, request_id, commit=False, current_stage=view.stage,
                    verification_state=view.verification, verification_progress=view.verification_progress,
                    verification_activity=view.verification_activity or None,
                )
                await db.commit()
        except Exception:  # noqa: BLE001 - the live screen must keep going even if a write fails
            logger.exception("Could not save live activity for %s", request_id)

    async def _flusher(self, active: ActiveRun) -> None:
        while True:
            await asyncio.sleep(self._FLUSH_SECONDS)
            await self._flush(active)

    async def _event(
        self,
        active: ActiveRun,
        *,
        kind: str,
        message: str,
        source: str = "supervisor",
        callout: Optional[RunEventCallout] = None,
    ) -> None:
        """Add a line to the Supervisor log: the screen, the stream and the database all get it."""
        event = RunEvent(
            event_id=f"ev-{active.run_view.analysis_id}-{uuid.uuid4().hex[:8]}",
            at=now_iso(),
            source=source,
            kind=kind,
            message=message,
            callout=callout,
        )
        active.run_view.events.append(event)
        await active.stream.emit("event", event.model_dump(mode="json"))
        try:
            async with self._write_db() as db:
                await runs_repo.add_event(
                    db, active.run_view.analysis_id, channel="supervisor_log", actor=source, kind=kind,
                    message=message, callout=callout.model_dump() if callout else None, occurred_at=event.at,
                )
        except Exception:  # noqa: BLE001
            logger.exception("Could not save a supervisor event")

    # ------------------------------------------------------------------ starting and stopping

    async def start_run(self, analysis_id: str, *, user_id: Optional[str], approver_name: str, auto: bool = False) -> None:
        """Start the run of an analysis whose plan was just approved (checkpoint 1)."""
        async with self._write_db() as db:
            row = await analyses_repo.get_request(db, analysis_id)
            if not row:
                raise ValueError("not_found")
            plan_row = await analyses_repo.current_plan(db, analysis_id)
            if not plan_row or plan_row["status"] != "approved":
                raise ValueError("plan_not_approved")
            request = analyses_repo.request_contract(row)
            plan = await analyses_repo.plan_contract(db, request, plan_row, enabled_only=True)
            if not plan.tasks:
                raise ValueError("plan_has_no_tasks")

            await runs_repo.create_run(db, request_id=analysis_id, plan_id=plan.plan_id, triggered_by=user_id, commit=False)
            await analyses_repo.set_request_status(db, analysis_id, "running", commit=False)
            for t in plan.tasks:
                await analyses_repo.update_task_fields(
                    db, t.task_id, state="queued", progress=0, status_line=f"Queued for {t.worker.value.replace('_', ' ')}"
                )
            await db.commit()

        now = now_iso()
        run_view = RunViewOut(
            analysis_id=analysis_id,
            title=row["title"],
            use_case=request.business_context.use_case,
            state="running",
            stage="plan",
            approved_at=now,
            approved_by=approver_name,
            started_at=now,
            finished_at=None,
            tasks=[
                RunTaskView(
                    task_id=t.task_id, worker=t.worker, state="queued", progress=0, sources=0,
                    activity=f"Queued for {t.worker.value.replace('_', ' ')}", log=[{"at": now, "text": "Task queued"}],
                )
                for t in plan.tasks
            ],
            events=[],
            verification="waiting",
            brief_id=None,
        )
        active = ActiveRun(run_view=run_view, stream=EventStream())
        active.requested_by_id = row.get("created_by") or user_id
        active.workspace_id = row["workspace_id"]
        self._runs[analysis_id] = active
        who = "automatically (monitor setting)" if auto else f"by {approver_name}"
        await self._event(
            active, kind="decision",
            message=f"Plan approved {who}. Launching {len(plan.tasks)} worker task{'s' if len(plan.tasks) != 1 else ''}.",
        )
        active.task = asyncio.create_task(self._execute_run(analysis_id, request, plan, row["title"]))

    async def cancel_run(self, analysis_id: str) -> bool:
        active = self._runs.get(analysis_id)
        now = now_iso()
        if active:
            if active.task and not active.task.done():
                active.task.cancel()
                try:
                    await active.task
                except asyncio.CancelledError:
                    pass
            active.run_view.state = "cancelled"
            active.run_view.finished_at = now
            if not active.stream.closed:
                await active.stream.emit("complete", {"state": "cancelled", "brief_id": None})
                active.stream.close()
        async with self._write_db() as db:
            run = await runs_repo.get_run(db, analysis_id)
            if not run or run["status"] not in runs_repo.ACTIVE:
                return False
            await runs_repo.update_run(db, analysis_id, status="cancelled", completed_at=now, commit=False)
            await analyses_repo.set_request_status(db, analysis_id, "cancelled", commit=False)
            await db.execute(
                "UPDATE research_tasks SET state = 'failed', error = 'Cancelled' WHERE parent_request_id = ? AND state IN ('queued','working')",
                (analysis_id,),
            )
            await db.commit()
        return True

    # ------------------------------------------------------------------ the run itself

    async def _store_results(self, results: list[WorkerResult], request_id: str, workspace_id: Optional[str]) -> None:
        async with self._write_db() as db:
            for wr in results:
                try:
                    await results_repo.write_worker_result(db, request_id, wr, commit=False)
                except Exception:  # noqa: BLE001 - keep the run going; the brief still has the result in memory
                    logger.exception("Could not store the result of task %s", wr.task_id)
                await analyses_repo.update_task_fields(db, wr.task_id, attempt=wr.attempt)
                try:
                    await self._store_metrics(db, request_id, wr)
                except Exception:  # noqa: BLE001 - typed metrics are additive; never fail the run for them
                    logger.exception("Could not store metrics of task %s", wr.task_id)
                if workspace_id and wr.worker == WorkerType.COMPETITOR_INTELLIGENCE:
                    await self._remember_competitors(db, workspace_id, wr)
            await db.commit()

    @staticmethod
    async def _store_metrics(db: Any, request_id: str, wr: WorkerResult) -> None:
        """Typed observations and the checklist outcomes a worker reported."""
        from edrak.db.repositories import metrics as metrics_repo
        from edrak.metrics.contracts import RequirementOutcome
        from edrak.metrics.requirements import observations_of

        await db.execute("DELETE FROM metrics WHERE request_id = ? AND worker = ? AND method = 'worker'",
                         (request_id, wr.worker.value))
        for obs in observations_of(wr):
            await metrics_repo.insert_metric(db, request_id, obs, worker=wr.worker.value, task_id=wr.task_id,
                                             attempt=wr.attempt, status=(obs.status.value if obs.status else 'unverified'), commit=False)
        required = {(r.get("metric_id"), str(r.get("entity", "")).lower()): bool(r.get("required", True))
                    for r in wr.metadata.get("requirements") or []}
        outcomes = []
        for raw in wr.metadata.get("requirement_outcomes") or []:
            try:
                o = RequirementOutcome.model_validate(raw)
            except Exception:  # noqa: BLE001
                continue
            outcomes.append((o, required.get((o.metric_id, o.entity.lower()), True)))
        await metrics_repo.write_outcomes(db, request_id, wr.task_id, outcomes, commit=False)

    async def _store_reconciled(self, request_id: str, node_output: dict[str, Any], request: Any = None) -> None:
        """After reconciliation: store each number's final status, then the derived figures and conflicts."""
        from edrak.briefing.derive import derive, record_conflicts
        from edrak.db.repositories import metrics as metrics_repo

        try:
            async with self._write_db() as db:
                for wr in node_output.get("results") or []:
                    await results_repo.add_evidence(db, request_id, wr, commit=False)
                    await self._store_metrics(db, request_id, wr)
                await db.commit()
                company = request.company_profile.name if request is not None else ""
                await derive(db, request_id, company)
                await record_conflicts(db, request_id)
                await metrics_repo.write_metric_points(db, request_id)
        except Exception:  # noqa: BLE001
            logger.exception("Could not store reconciled metrics for %s", request_id)

    @staticmethod
    async def _remember_competitors(db: Any, workspace_id: str, wr: WorkerResult) -> None:
        """Put the competitors the worker researched, with their official site and socials, on the watchlist."""
        from edrak.db.repositories import entities as entities_repo

        for c in wr.metadata.get("competitors") or []:
            if not isinstance(c, dict) or not (c.get("name") or "").strip():
                continue
            domains = c.get("official_domains") or []
            entity = await entities_repo.upsert_entity(
                db, workspace_id, kind="competitor", name=c["name"],
                website=c.get("website") or (f"https://{domains[0]}" if domains else None),
                discovered_by=c.get("discovered_by") or "user", discovery_reason=c.get("discovery_reason"),
                discovery_confidence=c.get("discovery_confidence"),
            )
            for link in c.get("social_accounts") or []:
                await entities_repo.add_entity_link(
                    db, entity["id"], link.get("platform", ""), link.get("url", ""),
                    verified=bool(link.get("verified")), found_on_url=link.get("found_on_url"),
                )

    async def _store_verification(self, verification: VerificationResult, results: list[WorkerResult], request_id: str) -> Optional[str]:
        gaps: list[dict[str, Any]] = []
        for wr in results:
            for g in wr.gaps:
                gaps.append({"worker": wr.worker.value, "subject": g, "suggested_action": "investigate"})
        for wr in results:
            for raw in wr.metadata.get("requirement_outcomes") or []:
                if isinstance(raw, dict) and raw.get("status") == "gap":
                    why = (raw.get("reason") or "not_found").replace("_", " ")
                    gaps.append({"worker": wr.worker.value, "subject": f"{raw.get('metric_id')} for {raw.get('entity')}",
                                 "description": f"Not established: {why}.", "suggested_action": "investigate"})
        for m in verification.control_summary.missing_information:
            gaps.append({"subject": m, "suggested_action": "investigate"})
        try:
            async with self._write_db() as db:
                vid = await results_repo.write_verification(db, verification, commit=False)
                await results_repo.write_gaps(db, request_id, gaps, commit=False)
                await db.commit()
                return vid
        except Exception:  # noqa: BLE001
            logger.exception("Could not store verification for %s", request_id)
            return None

    async def _store_replan_tasks(self, plan_id: str, request_id: str, tasks: list[Any], reasons: dict[str, str]) -> None:
        async with self._write_db() as db:
            known = await analyses_repo.task_ids(db, plan_id)
            position = len(known)
            for task in tasks:
                if task.task_id in known:
                    await analyses_repo.update_task_fields(db, task.task_id, attempt=task.attempt, state="working", progress=30)
                else:
                    await analyses_repo.insert_task(
                        db, plan_id, task, position=position, origin="replan",
                        reason=reasons.get(task.worker.value) or "Added by the Supervisor after verification.",
                    )
                    position += 1
            await db.commit()

    @staticmethod
    async def _decision_preference(active: ActiveRun, request: Any) -> dict[str, Any]:
        """The focus read from earlier decisions, or {"status": "none"}.

        Personalization is optional: any error here is logged and the run goes on without it.
        Embedding runs in a worker thread so the event loop keeps serving other requests.
        """
        none: dict[str, Any] = {"status": "none"}
        if not settings.PERSONALIZATION_ENABLED or not active.workspace_id:
            return none
        try:
            k = settings.PERSONALIZATION_HISTORY_K
            async with get_db() as db:
                history = await load_history(
                    db, active.workspace_id, request.business_context.use_case.value,
                    limit=max(HISTORY_POOL, k),
                )
            if not history:
                return none
            chosen = await asyncio.to_thread(
                select_relevant,
                history, request, k=k, threshold=settings.PERSONALIZATION_SIMILARITY_MIN,
                min_matches=settings.PERSONALIZATION_MIN_MATCHES, embed=embed_texts,
            )
            if not chosen:
                return none
            return infer_preference(
                chosen,
                aspect_bar=settings.PERSONALIZATION_ASPECT_BAR,
                focus_k=settings.PERSONALIZATION_FOCUS_K,
                half_life_days=settings.PERSONALIZATION_HALF_LIFE_DAYS,
            )
        except Exception:
            logger.exception("Decision personalization failed for %s; the run continues without it",
                             active.run_view.analysis_id)
            return none

    @staticmethod
    def _graph_config(
        request_id: str,
        *,
        company_name: str = "",
        user_id: str = "",
    ) -> dict[str, Any]:
        cfg: dict[str, Any] = {"configurable": {"thread_id": request_id}, "recursion_limit": 100}
        try:
            from edrak.core.observability import build_observability_config
            # Agent tags are added by each agent as it runs, so a tag means the agent really ran.
            tags = [company_name, "orchestration"] if company_name else ["orchestration"]
            obs_cfg = build_observability_config(
                trace_name=f"edrak-analysis-{request_id}",
                session_id=request_id,
                user_id=user_id or "default_user",
                tags=tags,
            )
            if obs_cfg.get("callbacks"):
                cfg["callbacks"] = obs_cfg["callbacks"]
            if obs_cfg.get("metadata"):
                cfg["metadata"] = obs_cfg["metadata"]
            if obs_cfg.get("tags"):
                cfg["tags"] = obs_cfg["tags"]
        except Exception:
            pass
        return cfg

    async def start_cross_signal_from_planning(self, analysis_id: str) -> dict[str, Any]:
        """Start Cross-Signal from the verified output recorded in this run's planning artifact."""
        artifact_path = _planning_artifact_path(analysis_id)
        verification = _verification_from_planning_artifact(artifact_path, analysis_id)
        async with self._write_db() as db:
            row = await analyses_repo.get_request(db, analysis_id)
        if row is None:
            raise ValueError("not_found")

        request = analyses_repo.request_contract(row)
        if request.request_id != analysis_id:
            raise ValueError("planning_artifact_request_mismatch")
        cross_signal_input = build_cross_signal_input(verification, request)

        from edrak.CrossSignal.graph import run_cross_signal
        from edrak.CrossSignal.tracing import trace_cross_signal

        trace_context = {"request_id": analysis_id}
        trace_cross_signal(
            "manual_start",
            trace_context,
            artifact_path=str(artifact_path),
            verified_findings=len(cross_signal_input.verified_findings),
        )
        try:
            output = await run_cross_signal(cross_signal_input)
        except Exception as exc:
            save_stage_artifacts(
                analysis_id,
                "cross_signal",
                cross_signal_input,
                {"status": "failed", "error": f"{type(exc).__name__}: {exc}"},
            )
            trace_cross_signal(
                "manual_failed",
                trace_context,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            raise

        result = output.model_dump(mode="json")
        # Same {status, cross_signal} shape the orchestrator writes, so brief refresh and the evaluator read it.
        save_stage_artifacts(
            analysis_id, "cross_signal", cross_signal_input, {"status": "completed", "cross_signal": result}
        )
        trace_cross_signal(
            "manual_completed",
            trace_context,
            output=result,
        )
        return result

    async def _execute_run(
        self,
        analysis_id: str,
        request: BusinessRequest,
        plan: ResearchPlan,
        analysis_title: str,
        *,
        resume: Any = None,
        from_checkpoint: bool = False,
    ) -> None:
        """Drive the graph until it finishes, stops for review, is paused, cancelled or fails.

        The graph is checkpointed by request id. A fresh run starts from the approved plan; a
        resumed one continues from its checkpoint, with the person's review answer if it stopped at
        checkpoint 2.
        """
        active = self._runs.get(analysis_id)
        if not active:
            return

        # Every LLM call this run makes, inside the graph or not (brief building, evaluation),
        # belongs to this workspace and to this run's Langfuse session.
        try:
            from edrak.core.observability import (
                set_current_feature,
                set_current_session_id,
                set_current_workspace,
            )

            set_current_workspace(active.workspace_id)
            set_current_feature("pipeline")
            set_current_session_id(analysis_id)
        except Exception:  # noqa: BLE001 - usage attribution must never stop a run
            pass

        run_view = active.run_view
        stream = active.stream
        sub_token = None
        # The run writes its prose in the language the analysis was drafted in.
        # This task has its own context, so the setting stays with this run.
        try:
            async with self._write_db() as db:
                row = await analyses_repo.get_request(db, analysis_id)
            set_output_language(((row or {}).get("form") or {}).get("language"))
        except Exception:  # noqa: BLE001 - an unknown language means English
            logger.exception("Could not read the run language for %s", analysis_id)
        flusher = asyncio.create_task(self._flusher(active))
        resuming = resume is not None or from_checkpoint
        bundle = active.evaluation_bundle
        # Which prompt versions this run used, for its traces' evaluations (core/prompts.py).
        prompt_record = record_prompt_versions(_planning_artifact_path(analysis_id).parent / PROMPT_VERSIONS_FILE)
        prompt_record.__enter__()

        try:
            if bundle is None:
                try:
                    bundle = await asyncio.to_thread(EvaluationArtifactBundle, analysis_id, request, plan)
                    active.evaluation_bundle = bundle
                except Exception:
                    logger.exception("Could not create evaluation artifact bundle for %s", analysis_id)

            if not resuming:
                run_view.stage = "dispatch"
                await stream.emit("stage_change", {"stage": "dispatch"})
                now = now_iso()
                for tv in run_view.tasks:
                    tv.state = "running"
                    tv.progress = 25
                    tv.activity = f"Connecting to data sources for {tv.worker.value.replace('_', ' ')}"
                    tv.log.append({"at": now, "text": "Worker dispatched"})
                    active.pending_lines.append(("worker_feed", tv.task_id, tv.worker.value, "Worker dispatched"))
                    active.dirty_cards.add(tv.task_id)
                    await stream.emit("task_update", tv.model_dump(mode="json"))
                run_view.stage = "workers"
                await stream.emit("stage_change", {"stage": "workers"})

            # From here until the run ends, every line a worker logs also reaches its card.
            loop = asyncio.get_running_loop()
            sub_token = action_log.subscribe(
                analysis_id,
                lambda agent, message: loop.call_soon_threadsafe(self._apply_activity, active, agent, message),
            )
            company_name = getattr(getattr(request, "company_profile", None), "name", "") or ""
            # The trace's user_id is how the Usage tab scopes runs to a workspace, so prefer the run's
            # own workspace over the profile's (which can be empty).
            workspace_id = active.workspace_id or getattr(getattr(request, "company_profile", None), "workspace_id", "") or ""
            config = self._graph_config(analysis_id, company_name=company_name, user_id=workspace_id)
            async with AsyncSqliteSaver.from_conn_string(str(settings.get_checkpoint_path())) as saver:
                saver.serde = _checkpoint_serializer()
                graph = build_graph(get_default_registry(), checkpointer=saver)
                if resuming:
                    snapshot = await graph.aget_state(config)
                    state: dict[str, Any] = dict(snapshot.values or {})
                    stream_input: Any = Command(resume=resume) if resume is not None else None
                else:
                    # Run the plan that was approved. Without it the graph plans again by itself.
                    preference = await self._decision_preference(active, request)
                    state = {"request": request, "plan": plan, "decision_preference": preference}
                    stream_input = {"request": request, "plan": plan, "decision_preference": preference}
                logger.info("Running the orchestration graph for %s (resume=%s)", analysis_id, resuming)

                async for chunk in graph.astream(stream_input, config, stream_mode="updates"):
                    if "__interrupt__" in chunk:
                        interrupts = chunk["__interrupt__"]
                        payload = interrupts[0].value if interrupts else {}
                        await self._record_graph(active, request, state, plan)
                        await self._pause_for_review(active, payload if isinstance(payload, dict) else {})
                        return
                    for node_name, node_output in chunk.items():
                        logger.info("LangGraph node [%s] completed", node_name)
                        if not isinstance(node_output, dict):
                            continue
                        for k, v in node_output.items():
                            if k in ("results", "outcomes"):
                                from edrak.orchestration.state import merge_by_task_id
                                state[k] = merge_by_task_id(state.get(k) or [], v)
                            else:
                                state[k] = v
                        if bundle is not None:
                            try:
                                await asyncio.to_thread(
                                    bundle.record_node, node_name, node_output, state
                                )
                            except Exception:
                                logger.exception(
                                    "Could not record evaluation artifact for %s node %s",
                                    analysis_id,
                                    node_name,
                                )
                        await self._on_node(active, node_name, node_output, state, plan, analysis_id)
                    if active.pause_requested:
                        await self._mark_paused(active)
                        return

                final = await graph.aget_state(config)
                state = dict(final.values or state)
                await self._finish(active, request, state.get("plan") or plan, analysis_title, state)
                await self._record_graph(active, request, state, plan)
                try:
                    await saver.adelete_thread(analysis_id)
                except Exception:  # noqa: BLE001 - a stale checkpoint is harmless
                    logger.debug("Could not delete the checkpoint of %s", analysis_id)

        except asyncio.CancelledError:
            logger.info("Analysis %s run cancelled", analysis_id)
            if bundle is not None:
                try:
                    await asyncio.to_thread(bundle.finish, "cancelled")
                except Exception:
                    logger.exception("Could not mark evaluation bundle cancelled for %s", analysis_id)
            run_view.state = "cancelled"
            run_view.finished_at = now_iso()
            await stream.emit("complete", {"state": "cancelled", "brief_id": None})
            stream.close()

        except Exception as exc:  # noqa: BLE001
            if bundle is not None:
                try:
                    await asyncio.to_thread(bundle.finish, "failed")
                except Exception:
                    logger.exception("Could not mark evaluation bundle failed for %s", analysis_id)
            logger.exception("Analysis %s run failed with error: %s", analysis_id, exc)
            now = now_iso()
            run_view.state = "failed"
            run_view.finished_at = now
            await self._event(active, kind="failure", message=f"The run stopped: {exc}"[:500])
            await stream.emit("error", {"message": str(exc)})
            await stream.emit("complete", {"state": "failed", "brief_id": None})
            stream.close()
            async with self._write_db() as db:
                await runs_repo.update_run(db, analysis_id, status="failed", completed_at=now, error=str(exc)[:1000], commit=False)
                await analyses_repo.set_request_status(db, analysis_id, "failed", failure_reason=str(exc)[:1000], commit=False)
                await db.commit()

        finally:
            prompt_record.__exit__(None, None, None)
            flusher.cancel()
            await self._flush(active)
            action_log.unsubscribe(analysis_id, sub_token)
            try:
                from edrak.core.observability import flush_observability
                flush_observability()
            except Exception:
                pass

    async def _record_graph(
        self, active: ActiveRun, request: BusinessRequest, state: dict[str, Any], plan: ResearchPlan
    ) -> None:
        from edrak.graph.connection import effective_graph_workspace_id, get_graph_settings
        from edrak.graph.ingestion.pipeline import GraphIngestor

        if not get_graph_settings().GRAPH_ENABLED:
            return
        if not active.workspace_id:
            logger.warning("Graph ingestion skipped for %s: no workspace ID", request.request_id)
            return
        graph_workspace_id = effective_graph_workspace_id(active.workspace_id)
        try:
            report = await GraphIngestor().aingest_run(
                request,
                workspace_id=graph_workspace_id,
                user_id=active.requested_by_id,
                status=state.get("status"),
                plan=state.get("plan") or plan,
                results=list(state.get("results") or []),
                verification=state.get("verification_result"),
                cross_signal=state.get("cross_signal"),
                decision=state.get("decision_analysis"),
            )
            if not report.ok:
                logger.warning("Graph ingestion incomplete for %s: %s", request.request_id, report.summary())
        except Exception:
            logger.exception("Graph ingestion failed for %s", request.request_id)

    # ------------------------------------------------------------------ checkpoint 2 and pausing

    async def _pause_for_review(self, active: ActiveRun, payload: dict[str, Any]) -> None:
        """The graph stopped at checkpoint 2. Record what the person must review and tell them."""
        view = active.run_view
        request_id = view.analysis_id
        async with self._write_db() as db:
            latest = await results_repo.latest_verification(db, request_id)
            review = await runs_repo.open_review(
                db, request_id, verification_id=latest["id"] if latest else None, payload=payload,
            )
            await runs_repo.update_run(db, request_id, status="awaiting_review", current_stage="review", commit=False)
            await analyses_repo.set_request_status(db, request_id, "awaiting_review", commit=False)
            await notifications_repo.notify(
                db, workspace_id=active.workspace_id or "", kind="run_awaiting_review",
                title=f"Review what was found: {view.title}",
                body=payload.get("summary"), request_id=request_id, commit=False,
            )
            await db.commit()
        view.state = "awaiting_review"
        view.stage = "review"
        view.paused_since = review["created_at"]
        view.review = {**payload, "review_id": review["id"], "round": review["round"]}
        found = f"{payload.get('findings_verified', 0)} of {payload.get('findings_total', 0)} findings verified"
        await self._event(
            active, kind="review",
            message=f"Checkpoint 2: verification is done ({found}). The run waits for your review.",
            callout=RunEventCallout(text=str(payload.get("summary") or ""), highlight=None),
        )
        await active.stream.emit("review_required", view.review)

    async def submit_review(
        self,
        analysis_id: str,
        *,
        decision: str,
        tasks: list[dict[str, Any]],
        note: Optional[str],
        user_id: Optional[str],
        user_name: str,
    ) -> None:
        """Resume a run waiting at checkpoint 2 with the person's decision."""
        if decision not in ("continue", "replan", "stop"):
            raise ValueError("invalid_decision")
        async with self._write_db() as db:
            review = await runs_repo.pending_review(db, analysis_id)
            if review is None:
                raise ValueError("no_pending_review")
            if not await runs_repo.resolve_review(
                db, review["id"], decision=decision, edited_tasks=tasks, note=note, decided_by=user_id,
            ):
                raise ValueError("no_pending_review")
            await runs_repo.update_run(db, analysis_id, status="running", commit=False)
            await analyses_repo.set_request_status(db, analysis_id, "running", commit=False)
            await db.commit()
            paused_ms, paused_since = await runs_repo.review_pause(db, analysis_id)
        active = await self._active_for(analysis_id)
        words = {"continue": "continue to synthesis", "replan": "send workers out again", "stop": "stop and write the brief"}
        active.run_view.state = "running"
        active.run_view.review = None
        # The clock resumes: the review just decided now counts as paused time.
        active.run_view.paused_ms = paused_ms
        active.run_view.paused_since = paused_since
        await self._event(active, source="user", kind="decision", message=f"{user_name} chose to {words[decision]}." + (f" Note: {note}" if note else ""))
        request, plan = await self._request_and_plan(analysis_id)
        active.task = asyncio.create_task(
            self._execute_run(analysis_id, request, plan, active.run_view.title,
                              resume={"decision": decision, "tasks": tasks, "note": note})
        )

    async def pause_run(self, analysis_id: str) -> bool:
        active = self._runs.get(analysis_id)
        if not active or not active.task or active.task.done() or active.run_view.state != "running":
            return False
        active.pause_requested = True
        await self._event(active, source="user", kind="info", message="Pause requested. The run stops after the current step.")
        return True

    async def _mark_paused(self, active: ActiveRun) -> None:
        active.pause_requested = False
        active.run_view.state = "paused"
        async with self._write_db() as db:
            await runs_repo.update_run(db, active.run_view.analysis_id, status="paused", commit=False)
            await analyses_repo.set_request_status(db, active.run_view.analysis_id, "paused", commit=False)
            await db.commit()
        await self._event(active, kind="info", message="The run is paused. Resume it to continue from this step.")
        await active.stream.emit("paused", {"state": "paused"})

    async def resume_run(self, analysis_id: str) -> None:
        async with self._write_db() as db:
            run = await runs_repo.get_run(db, analysis_id)
            if not run or run["status"] != "paused":
                raise ValueError("not_paused")
            await runs_repo.update_run(db, analysis_id, status="running", commit=False)
            await analyses_repo.set_request_status(db, analysis_id, "running", commit=False)
            await db.commit()
        active = await self._active_for(analysis_id)
        active.run_view.state = "running"
        await self._event(active, source="user", kind="info", message="Run resumed.")
        request, plan = await self._request_and_plan(analysis_id)
        active.task = asyncio.create_task(
            self._execute_run(analysis_id, request, plan, active.run_view.title, from_checkpoint=True)
        )

    async def _request_and_plan(self, analysis_id: str) -> tuple[BusinessRequest, ResearchPlan]:
        async with self._write_db() as db:
            row = await analyses_repo.get_request(db, analysis_id)
            run = await runs_repo.get_run(db, analysis_id)
            if not row or not run:
                raise ValueError("not_found")
            request = analyses_repo.request_contract(row)
            plan_row = await fetch_one(db, "SELECT * FROM research_plans WHERE plan_id = ?", (run["plan_id"],))
            plan = await analyses_repo.plan_contract(db, request, plan_row or {"plan_id": run["plan_id"], "created_at": run["created_at"]})
        return request, plan

    async def _active_for(self, analysis_id: str) -> ActiveRun:
        """The in-memory run, rebuilt from the database after a restart."""
        active = self._runs.get(analysis_id)
        if active is not None:
            return active
        async with self._write_db() as db:
            view = await self.view_from_db(db, analysis_id, None)
            row = await analyses_repo.get_request(db, analysis_id)
        if view is None or row is None:
            raise ValueError("not_found")
        active = ActiveRun(run_view=view, stream=EventStream())
        active.workspace_id = row["workspace_id"]
        active.requested_by_id = row.get("created_by")
        self._runs[analysis_id] = active
        return active

    async def notify_instead(self, analysis_id: str) -> None:
        async with self._write_db() as db:
            await runs_repo.update_run(db, analysis_id, notify_instead=1)
        active = self._runs.get(analysis_id)
        if active:
            active.run_view.notify_instead = True

    async def _on_node(
        self,
        active: ActiveRun,
        node_name: str,
        node_output: dict[str, Any],
        state: dict[str, Any],
        plan: ResearchPlan,
        analysis_id: str,
    ) -> None:
        run_view = active.run_view
        stream = active.stream
        now = now_iso()

        if node_name == "metrics":
            await self._store_reconciled(analysis_id, node_output, request=state.get("request"))
            return

        if node_name == "dispatch":
            results: list[WorkerResult] = list(node_output.get("results") or [])
            await self._store_results(results, analysis_id, active.workspace_id)
            for wr in results:
                for tv in run_view.tasks:
                    if tv.worker != wr.worker:
                        continue
                    name = wr.worker.value.replace("_", " ")
                    gap = wr.gaps[0] if wr.gaps else None
                    tv.sources = len(wr.evidence)
                    if wr.status in (WorkerStatus.COMPLETED, WorkerStatus.PARTIAL):
                        summary = f"Found {len(wr.findings)} findings across {len(wr.evidence)} sources."
                        tv.state, tv.progress, tv.error = "done", 100, None
                        tv.activity = summary
                        tv.log.append({"at": now, "text": summary + (f" Gap: {gap}" if gap else "")})
                        await self._event(
                            active, source=wr.worker.value, kind="gap" if gap else "info",
                            message=f"Complete. {summary}" + (f" Gap reported: {gap}" if gap else ""),
                        )
                    elif wr.status == WorkerStatus.NO_EVIDENCE:
                        # It ran and searched, and found nothing. That is not a crash.
                        reason = gap or "No matching evidence was found."
                        tv.state, tv.progress, tv.error = "done", 100, None
                        tv.activity = f"No evidence found. {reason}"
                        tv.log.append({"at": now, "text": f"No evidence found. {reason}"})
                        await self._event(active, source=wr.worker.value, kind="gap", message=f"No evidence found. {reason}")
                    else:
                        reason = wr.error or gap or "The worker stopped without a result."
                        tv.state, tv.progress, tv.error = "failed", max(tv.progress, 0), reason
                        tv.activity = f"Failed: {reason}"
                        tv.log.append({"at": now, "text": f"Failed: {reason}"})
                        await self._event(
                            active, source=wr.worker.value, kind="failure", message=f"Failed: {reason}",
                            callout=RunEventCallout(
                                text=f"Continue without the {name} worker. Verification and the brief will mark the evidence as partial.",
                                highlight=None,
                            ),
                        )
                    active.dirty_cards.add(tv.task_id)
                    await stream.emit("task_update", tv.model_dump(mode="json"))

            # Once every worker has reported, verification is what is running.
            if run_view.stage == "workers" and all(tv.state in ("done", "failed") for tv in run_view.tasks):
                run_view.stage = "verify"
                run_view.verification = "running"
                run_view.verification_progress = 0
                run_view.verification_activity = "Starting verification"
                active.verification_dirty = True
                await stream.emit("stage_change", {"stage": "verify"})
                await stream.emit("verification", {"status": "running"})
                await self._event(
                    active, kind="info",
                    message="All workers have reported. Verification is checking completeness, source quality and contradictions.",
                )

        elif node_name == "verify":
            v_res = node_output.get("verification_result")
            v_dec = node_output.get("verification")
            status_val = v_dec.status.value if v_dec else "assessed"
            findings_count = len(v_res.findings) if v_res else 0
            if v_res is not None:
                await self._store_verification(v_res, list(state.get("results") or []), analysis_id)
            run_view.verification = "done"
            run_view.verification_progress = 100
            active.verification_dirty = True
            await stream.emit("verification", {"status": "done"})
            await self._event(
                active, source="verification", kind="info",
                message=f"Verification completed: {findings_count} findings evaluated ({status_val.replace('_', ' ')}).",
            )
            if status_val in ("replan_required", "retry_required"):
                actions = list(v_dec.targeted_actions) if v_dec else []
                names = ", ".join(sorted({a.worker.value.replace("_", " ") for a in actions}))
                await self._event(
                    active, kind="replan",
                    message=v_dec.summary if v_dec else "Verification suggests more research.",
                    callout=RunEventCallout(
                        text=f"The Supervisor proposes sending {names or 'some workers'} out again. You decide at the review.",
                        highlight=None,
                    ),
                )
            run_view.stage = "review"
            await stream.emit("stage_change", {"stage": "review"})

        elif node_name == "replan":
            replan_tasks = node_output.get("replan_tasks") or (
                node_output["plan"].tasks if node_output.get("plan") is not None else []
            )
            v_dec = state.get("verification")
            reasons = {a.worker.value: a.reason for a in (v_dec.targeted_actions if v_dec else [])}
            await self._store_replan_tasks(plan.plan_id, analysis_id, list(replan_tasks), reasons)
            run_view.stage = "workers"
            run_view.verification = "waiting"
            await stream.emit("stage_change", {"stage": "workers"})
            for tv in run_view.tasks:
                if any(rt.worker == tv.worker for rt in replan_tasks):
                    self._restart_card(active, tv, "Re-dispatched for targeted refinement", now)
                    await stream.emit("task_update", tv.model_dump(mode="json"))
            known = {tv.worker for tv in run_view.tasks}
            for rt in replan_tasks:
                if rt.worker not in known:
                    card = RunTaskView(task_id=rt.task_id, worker=rt.worker, state="running", progress=30,
                                       activity="Added by the re-plan", log=[{"at": now, "text": "Added by the re-plan"}])
                    run_view.tasks.append(card)
                    active.round_base[card.task_id] = 1
                    await stream.emit("task_update", card.model_dump(mode="json"))

        elif node_name == "human_review":
            choice = node_output.get("review_decision") or "continue"
            if choice == "replan" and node_output.get("replan_tasks"):
                # The person edited the tasks: those go out directly.
                tasks = list(node_output["replan_tasks"])
                await self._store_replan_tasks(plan.plan_id, analysis_id, tasks, {})
                run_view.stage = "workers"
                run_view.verification = "waiting"
                await stream.emit("stage_change", {"stage": "workers"})
                for tv in run_view.tasks:
                    if any(t.worker == tv.worker for t in tasks):
                        self._restart_card(active, tv, "Going again on your instructions", now)
                        await stream.emit("task_update", tv.model_dump(mode="json"))
            elif choice == "stop":
                run_view.stage = "brief"
                await stream.emit("stage_change", {"stage": "brief"})
            else:
                run_view.stage = "synthesize" if choice == "continue" else run_view.stage
                await stream.emit("stage_change", {"stage": run_view.stage})

        elif node_name == "cross_signal":
            run_view.stage = "synthesize"
            await stream.emit("stage_change", {"stage": "synthesize"})
            await self._event(active, source="synthesis", kind="info",
                              message="Cross-domain signals identified. Preparing the decision analysis.")

        elif node_name == "decision_analysis":
            await self._event(active, source="synthesis", kind="info", message="Decision analysis written. Building the brief.")

        elif node_name == "finalize":
            run_view.stage = "brief"
            await stream.emit("stage_change", {"stage": "brief"})

    async def _finish(
        self,
        active: ActiveRun,
        request: BusinessRequest,
        plan: ResearchPlan,
        analysis_title: str,
        state: dict[str, Any],
    ) -> None:
        run_view = active.run_view
        analysis_id = run_view.analysis_id
        results = state.get("results") or []
        verification: Optional[VerificationResult] = state.get("verification_result")
        orchestration_result: OrchestrationResult = state.get("orchestration_result") or OrchestrationResult(
            request_id=request.request_id, status=RunStatus.COMPLETED, plan=plan, results=results,
        )
        # Stopping at the review ends the run early: what was found is kept, marked partial.
        is_partial = orchestration_result.status == RunStatus.PARTIAL or state.get("review_decision") == "stop"
        final_state = "partial" if is_partial else "completed"
        now = now_iso()
        if active.evaluation_bundle is not None:
            try:
                await asyncio.to_thread(
                    active.evaluation_bundle.save_orchestration_result, orchestration_result
                )
                await asyncio.to_thread(active.evaluation_bundle.finish, final_state)
            except Exception:
                logger.exception("Could not finalize evaluation artifacts for %s", analysis_id)

        async with self._write_db() as db:
            requested_by = None
            if active.requested_by_id:
                user = await fetch_one(db, "SELECT full_name FROM users WHERE id = ?", (active.requested_by_id,))
                requested_by = user["full_name"] if user else None
            numbers = await results_repo.evidence_numbers(db, analysis_id)
            v3 = None
            try:
                from edrak.briefing.build import build_v3

                v3 = await build_v3(db, request, list(results), state.get("cross_signal"), numbers, goal=request.goal)
            except Exception:  # noqa: BLE001 - the brief still saves without typed cards; the gap is logged
                logger.exception("Typed brief cards failed for %s", analysis_id)

            def build(brief_id: str, number: int) -> dict[str, Any]:
                # Guardrail: the brief is checked before it is saved (citations, numbers, no verdicts).
                return check_brief(build_brief(
                    brief_id=brief_id,
                    brief_no=number,
                    analysis_id=analysis_id,
                    analysis_title=analysis_title,
                    title=analysis_title,
                    use_case=request.business_context.use_case.value,
                    created_at=now,
                    requested_by=requested_by or "",
                    request=request,
                    orchestration=orchestration_result,
                    verification=verification,
                    cross_signal=state.get("cross_signal"),
                    decision_analysis=state.get("decision_analysis"),
                    evidence_numbers=numbers,
                    v3=v3,
                ))

            saved = await briefs_repo.save_brief(
                db, workspace_id=active.workspace_id or "", request_id=analysis_id,
                requested_by=active.requested_by_id, build=build,
            )
            if saved["document"].get("cards"):
                from edrak.db.repositories import cards as cards_repo

                await cards_repo.insert_initial(db, saved["id"], list(saved["document"]["cards"].values()), commit=False)
            try:
                from edrak.briefing.index import index_brief

                await index_brief(db, saved["id"], saved["document"])
            except Exception:  # noqa: BLE001 - chat falls back to the evidence tables if indexing fails
                logger.exception("Could not index brief %s", saved["id"])
            guard = saved["document"].get("guardrails") or {}
            for check in guard.get("checks", [])[:50]:
                await guardrails_repo.record(
                    db, workspace_id=active.workspace_id or "", stage="output", check_name=check.get("check", "output"),
                    severity="medium" if check.get("check") == "unsupported_number" else "low",
                    action=check.get("action", "flagged"), detail=check, request_id=analysis_id, commit=False,
                )
            await runs_repo.update_run(db, analysis_id, status=final_state, current_stage="done", completed_at=now, commit=False)
            await analyses_repo.set_request_status(db, analysis_id, final_state, commit=False)
            await notifications_repo.notify(
                db, workspace_id=active.workspace_id or "", kind="brief_ready",
                title=f"Brief {saved['number']:04d} is ready: {analysis_title}",
                body="Verified with gaps marked." if final_state == "partial" else "Verified.",
                brief_id=saved["id"], commit=False,
            )
            await db.commit()

        from edrak.i18n.localize import schedule_brief_translation

        schedule_brief_translation(saved["document"])
        run_view.state = final_state
        run_view.stage = "brief"
        run_view.finished_at = now
        run_view.brief_id = saved["id"]
        await self._event(active, kind="info", message="The brief is ready.")
        # Quality scores are computed in the background; the brief does not wait for them.
        from edrak.evaluation.run import schedule_evaluation

        schedule_evaluation(analysis_id)
        # A monitor run is compared with the monitor's previous run, which raises alerts.
        from edrak.monitoring.scheduler import after_monitor_run

        try:
            await after_monitor_run(analysis_id, saved["id"])
        except Exception:  # noqa: BLE001 - alerts never fail a run
            logger.exception("Change detection failed for %s", analysis_id)
        await active.stream.emit("complete", {"state": final_state, "brief_id": saved["id"]})
        active.stream.close()
        logger.info("Analysis %s run completed (%s)", analysis_id, final_state)


# Global singleton instance
run_manager = RunManager()
