"""Golden-dataset evaluation as a fixed pipeline inside Langfuse.

One trigger does three things:

1. **Sync** ``Evaluation/golden/combined_golden_dataset.json`` into the Langfuse dataset
   ``edrak-golden-evaluation``: one item per evaluated unit (the four workers and the
   verification, cross_signal and decision_analysis stages). Items are upserted by a fixed id,
   so re-syncing updates them in place instead of adding duplicates.
2. **Evaluate** a finished pipeline run (``artifacts/runs/<run_id>``) with the existing
   golden evaluator (``Evaluation/generic/evaluator.py``: DeepEval G-Eval judge, second pass,
   deterministic checks). It writes the usual
   ``Evaluation/run_evaluations/<run_id>/run_evaluation_report.json``. An existing report can be
   uploaded instead of re-judging.
3. **Publish** the report as a Langfuse experiment run on that dataset. Every unit becomes one row,
   with its scores (coverage, strict coverage, judge quality metrics, grounding checks) as
   columns. The run also gets aggregate scores. Each row's output holds the per-finding verdicts,
   limitations and recommended enhancements, so the whole report can be read in Langfuse.

Entry points:

* ``POST /api/evaluation/langfuse/trigger``: the webhook behind the dataset's
  "Run experiment" button in Langfuse (see ``api/routers/langfuse_eval.py``).
* ``python Evaluation/run_golden_langfuse.py``: the same pipeline from a terminal or CI.
* ``airflow-jobs/dags/edrak_golden_evaluation.py``: runs it every night on the finished runs that have
  not been published yet (see ``pending_runs``).
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean
from typing import Any, Optional

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[4]
DATASET_NAME = "edrak-golden-evaluation"
EXPERIMENT_NAME = "EDRAK golden evaluation"
GOLDEN_PATH = REPO_ROOT / "Evaluation" / "golden" / "combined_golden_dataset.json"
EVALUATOR_PATH = REPO_ROOT / "Evaluation" / "generic" / "evaluator.py"
RUNS_DIR = REPO_ROOT / "artifacts" / "runs"
REPORTS_DIR = REPO_ROOT / "Evaluation" / "run_evaluations"

WORKER_UNITS = ("competitor_intelligence", "customer_trends", "internal_intelligence", "market_intelligence")
STAGE_UNITS = ("verification", "cross_signal", "decision_analysis")
UNITS = WORKER_UNITS + STAGE_UNITS
# Where each stage's rubric lives in the combined golden file. The verification stage is judged
# against the general stage rubric, not the trace-specific 19-case verification golden.
STAGE_GOLDEN_KEYS = {
    "verification": "verification_stage_rubric",
    "cross_signal": "cross_signal",
    "decision_analysis": "decision_analysis",
}

REPORT_FILE = "run_evaluation_report.json"
PUBLISHED_MARKER = "langfuse_published.json"

_SAFE_RUN_ID = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
_RUN_LOCK = threading.Lock()
_MAX_REASON = 600


# --------------------------------------------------------------------------- helpers


def _read_json(path: Path) -> Any:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None  # drop NaN


def _short(text: Any, limit: int = _MAX_REASON) -> str:
    text = "" if text is None else str(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _item_id(unit: str) -> str:
    # Langfuse item ids are global across datasets, so namespace them.
    return f"{DATASET_NAME}:{unit}"


def get_git_context() -> dict[str, str]:
    from edrak.evaluation.langfuse_runner import get_git_context as _ctx

    return _ctx()


def get_client() -> Any:
    from edrak.core.observability import get_langfuse_client, is_observability_enabled

    if not is_observability_enabled():
        raise RuntimeError("Langfuse is disabled: set LANGFUSE_ENABLED=true and the Langfuse keys in .env.")
    client = get_langfuse_client()
    if client is None:
        raise RuntimeError("Could not initialise the Langfuse client; check LANGFUSE_HOST and the keys.")
    return client


# --------------------------------------------------------------------------- 1. dataset sync


def _expected_findings(rubric: dict[str, Any]) -> list[dict[str, Any]]:
    findings = []
    for case in rubric.get("test_cases") or []:
        golden = case.get("golden_reference") or {}
        for f in golden.get("expected_findings") or []:
            findings.append({
                "id": f.get("id"),
                "requirement_id": f.get("requirement_id"),
                "test_case_id": (case.get("test_case") or {}).get("id"),
                "finding": f.get("finding"),
                "primary_claim": f.get("primary_claim"),
                "acceptance_criteria": f.get("acceptance_criteria") or [],
                "priority": f.get("priority", "mandatory"),
            })
    return findings


def golden_items(golden: dict[str, Any]) -> list[dict[str, Any]]:
    """One dataset item per evaluated unit, built from the combined golden file."""
    items = []
    workers = golden.get("worker_datasets") or {}
    for unit in UNITS:
        kind = "worker" if unit in WORKER_UNITS else "stage"
        rubric = workers.get(unit) if kind == "worker" else golden.get(STAGE_GOLDEN_KEYS[unit])
        if not isinstance(rubric, dict):
            logger.warning("Golden dataset has no rubric for %s; skipping it", unit)
            continue
        definition = rubric.get("worker_definition") or {}
        expected = _expected_findings(rubric)
        items.append({
            "id": _item_id(unit),
            "input": {
                "unit": unit,
                "kind": kind,
                "goal": definition.get("goal") or rubric.get("use_case_goal"),
                "focus": definition.get("focus"),
                "research_requirements": rubric.get("research_requirements") or [],
            },
            "expected_output": {
                "mandatory_findings": [f for f in expected if f["priority"] == "mandatory"],
                "optional_findings": [f for f in expected if f["priority"] != "mandatory"],
            },
            "metadata": {
                "unit": unit,
                "kind": kind,
                "golden_dataset": golden.get("dataset_name"),
                "golden_version": rubric.get("dataset_version") or golden.get("dataset_version"),
                "snapshot_date": golden.get("snapshot_date"),
            },
        })
    return items


def sync_golden_dataset(client: Any, golden_path: Optional[Path] = None) -> int:
    """Create or update the Langfuse dataset from the golden file. Returns the item count."""
    golden_path = Path(golden_path or GOLDEN_PATH)
    golden = _read_json(golden_path)
    try:
        client.create_dataset(
            name=DATASET_NAME,
            description=(
                "EDRAK golden benchmark: one item per worker and stage. Each run of the "
                "'EDRAK golden evaluation' experiment scores a pipeline run against it."
            ),
            metadata={
                "source": str(golden_path.relative_to(REPO_ROOT)) if golden_path.is_relative_to(REPO_ROOT) else str(golden_path),
                "dataset_version": golden.get("dataset_version"),
                "snapshot_date": golden.get("snapshot_date"),
            },
        )
    except Exception as exc:  # already exists
        logger.debug("create_dataset(%s): %s", DATASET_NAME, exc)
    items = golden_items(golden)
    for item in items:
        client.create_dataset_item(dataset_name=DATASET_NAME, **item)
    client.flush()
    logger.info("Synced %d golden items to Langfuse dataset %s", len(items), DATASET_NAME)
    return len(items)


# --------------------------------------------------------------------------- 2. evaluate a run


def is_complete_run(path: Path) -> bool:
    """A finished pipeline run: the last stage wrote its output and some worker task did too."""
    if not (path / "stages" / "decision_analysis" / "output.json").is_file():
        return False
    return any(
        (task / "output.json").is_file()
        for worker in WORKER_UNITS if (path / worker).is_dir()
        for task in (path / worker).iterdir() if task.is_dir()
    )


def resolve_run_dir(run_id: Optional[str] = None, runs_dir: Optional[Path] = None) -> Path:
    """``run_id`` of a folder under artifacts/runs, or ``None``/"latest" for the newest finished run.

    "latest" skips runs that are still in progress or stopped early (no decision_analysis output
    yet), so an unfinished analysis is never evaluated by accident.
    """
    runs_dir = Path(runs_dir or RUNS_DIR)
    if run_id and run_id != "latest":
        if not _SAFE_RUN_ID.match(run_id):
            raise ValueError(f"Invalid run id: {run_id!r}")
        path = runs_dir / run_id
        if not path.is_dir():
            raise ValueError(f"No run folder at {path}")
        return path
    candidates = [
        p for p in runs_dir.iterdir()
        if p.is_dir() and _SAFE_RUN_ID.match(p.name) and is_complete_run(p)
    ] if runs_dir.is_dir() else []
    if not candidates:
        raise ValueError(
            f"No finished pipeline run under {runs_dir} (a finished run has "
            "stages/decision_analysis/output.json and worker output.json files)"
        )
    return max(candidates, key=lambda p: (p / "stages" / "decision_analysis" / "output.json").stat().st_mtime)


def _decision_output(run_dir: Path) -> Path:
    return run_dir / "stages" / "decision_analysis" / "output.json"


def report_path_for(run_id: str, reports_dir: Optional[Path] = None) -> Path:
    if not _SAFE_RUN_ID.match(run_id):
        raise ValueError(f"Invalid run id: {run_id!r}")
    return Path(reports_dir or REPORTS_DIR) / run_id / REPORT_FILE


def is_published(run_id: str, reports_dir: Optional[Path] = None) -> bool:
    return (report_path_for(run_id, reports_dir).parent / PUBLISHED_MARKER).is_file()


def mark_published(run_id: str, info: dict[str, Any], reports_dir: Optional[Path] = None) -> None:
    marker = report_path_for(run_id, reports_dir).parent / PUBLISHED_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({
        "published_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        **{k: v for k, v in info.items() if isinstance(v, (str, int, float, bool, type(None)))},
    }, indent=2), encoding="utf-8")


def pending_runs(
    *,
    since_days: float = 3,
    limit: int = 5,
    runs_dir: Optional[Path] = None,
    reports_dir: Optional[Path] = None,
    now: Optional[datetime] = None,
) -> list[str]:
    """Finished runs from the last ``since_days`` days that are not in Langfuse yet, oldest first.

    This is what the nightly job evaluates. A run counts as done once its report was published
    (``langfuse_published.json`` next to the report), whether by the nightly job, the Langfuse button
    or the CLI, so nothing is judged or published twice. ``limit`` caps one night's judge cost; the
    rest wait for the next night (newest runs are kept).
    """
    runs_dir = Path(runs_dir or RUNS_DIR)
    if not runs_dir.is_dir():
        return []
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=since_days)
    found = []
    for run in runs_dir.iterdir():
        if not (run.is_dir() and _SAFE_RUN_ID.match(run.name) and is_complete_run(run)):
            continue
        finished = datetime.fromtimestamp(_decision_output(run).stat().st_mtime, timezone.utc)
        if finished < cutoff or is_published(run.name, reports_dir):
            continue
        found.append((finished, run.name))
    found.sort()
    return [name for _, name in found[-limit:]] if limit > 0 else [name for _, name in found]


def has_results(report: dict[str, Any]) -> bool:
    return bool(report.get("workers")) or any(
        isinstance(s, dict) and s.get("status") != "missing" for s in (report.get("stages") or {}).values()
    )


def evaluate_only(run_id: str, *, resume_from: Optional[str] = None, rejudge: bool = False) -> Path:
    """Judge one run and write its report (step 2 alone). An existing report is reused unless
    ``rejudge``, so a retry after a failed publish does not pay for the judge again."""
    run_dir = resolve_run_dir(run_id)
    path = report_path_for(run_dir.name)
    if path.is_file() and not rejudge and not resume_from:
        logger.info("Report for %s already exists; reusing it", run_dir.name)
    else:
        logger.info("Evaluating pipeline run %s against the golden dataset", run_dir.name)
        evaluate_run(run_dir, out_dir=path.parent, resume_from=resume_from)
    report = _read_json(path)
    if not has_results(report):
        raise RuntimeError(
            f"Nothing to publish for run {run_dir.name}: the evaluation found no worker or stage output "
            f"({'; '.join((report.get('errors') or [])[:3])})"
        )
    return path


def publish_only(run_id: str, *, trigger: str = "manual", client: Any = None) -> dict[str, Any]:
    """Publish an existing report (step 3 alone) and mark the run as published."""
    path = report_path_for(run_id)
    if not path.is_file():
        raise ValueError(f"No report for run {run_id} at {path}; evaluate it first")
    report = _read_json(path)
    if not has_results(report):
        raise RuntimeError(f"Nothing to publish for run {run_id}: the report has no worker or stage results")
    client = client or get_client()
    result = publish_report(client, report, trigger=trigger)
    info = {
        "run_id": report.get("run_id") or run_id,
        "trigger": trigger,
        "experiment_url": getattr(result, "experiment_url", None) or getattr(result, "dataset_run_url", None),
    }
    mark_published(run_id, info)
    return info


def _load_evaluator() -> Any:
    name = "edrak_golden_evaluator"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, EVALUATOR_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load the golden evaluator from {EVALUATOR_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def evaluate_run(
    run_dir: Path,
    *,
    golden_path: Optional[Path] = None,
    out_dir: Optional[Path] = None,
    config: Optional[dict[str, Any]] = None,
    resume_from: Optional[str] = None,
) -> dict[str, Any]:
    """Run the golden evaluator over one pipeline run and return its summary report."""
    out_dir = out_dir or REPORTS_DIR / run_dir.name
    evaluator = _load_evaluator()
    return evaluator.evaluate_run_artifacts(
        run_dir, out_dir, _read_json(Path(golden_path or GOLDEN_PATH)), config=config or {}, resume_from=resume_from,
    )


# --------------------------------------------------------------------------- 3. report -> scores


def _score(name: str, value: Any, comment: Any = None, *, boolean: bool = False) -> Optional[dict[str, Any]]:
    if boolean:
        if value is None:
            return None
        return {"name": name, "value": 1.0 if value else 0.0, "comment": _short(comment) or None, "data_type": "BOOLEAN"}
    number = _num(value)
    if number is None:
        return None
    return {"name": name, "value": round(number, 4), "comment": _short(comment) or None}


def _finding_rows(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for r in results or []:
        rows.append({
            "finding_id": r.get("finding_id"),
            "requirement_id": r.get("requirement_id"),
            "title": r.get("title"),
            "status": r.get("final_status") or r.get("status"),
            "score": _num(r.get("final_score", r.get("score"))),
            "reason": _short(r.get("reason")),
            "criteria": [
                {"criterion": _short(c.get("criterion"), 300), "score": _num(c.get("score")), "status": c.get("status")}
                for c in r.get("criteria_results") or []
            ],
        })
    return rows


def _status_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for r in rows:
        counts[str(r.get("status"))] = counts.get(str(r.get("status")), 0) + 1
    return counts


def worker_unit(entry: dict[str, Any]) -> dict[str, Any]:
    ev = entry.get("evaluation") or {}
    det = ev.get("deterministic_checks") or {}
    quality = ev.get("worker_result_quality") or {}
    metrics = quality.get("metrics") or {}
    scope = ev.get("scope_compliance") or {}
    rows = _finding_rows(ev.get("finding_results"))
    counts = _status_counts(rows)
    scores = [
        _score("coverage_score", ev.get("coverage_score"),
               f"Mandatory findings: {counts}. {ev.get('coverage_definition') or ''}"),
        _score("strict_coverage_score", ev.get("strict_coverage_score"), "Share of mandatory findings fully covered."),
        _score("quality_overall", quality.get("overall_score"), quality.get("aggregation")),
    ]
    for metric in ("relevancy", "correctness", "faithfulness", "completeness"):
        m = metrics.get(metric) or {}
        scores.append(_score(f"quality_{metric}", m.get("score"), m.get("reason")))
    scores += [
        _score("evidence_reference_rate", det.get("evidence_reference_rate")),
        _score("reference_resolution_rate", det.get("reference_resolution_rate")),
        _score("findings_with_unsupported_numbers", det.get("findings_with_unsupported_numbers"),
               "Findings whose numbers were not found in the extracted evidence (a count)."),
        _score("scope_policy_pass", scope.get("scope_policy_pass"), scope.get("policy"), boolean=True),
    ]
    return {
        "unit": entry.get("worker"),
        "kind": "worker",
        "status": entry.get("status"),
        "error": entry.get("error"),
        "counts": {
            "findings": entry.get("finding_count"),
            "evidence": entry.get("evidence_count"),
            "gaps": entry.get("gap_count"),
            "mandatory_findings": ev.get("mandatory_finding_count"),
            "golden_status": counts,
        },
        "scores": [s for s in scores if s],
        "finding_results": rows,
        "scope": {k: scope.get(k) for k in ("competitor_presence", "scope_violations", "scope_policy_pass") if k in scope},
        "limitations": ev.get("limitations") or [],
        "recommended_enhancements": ev.get("recommended_enhancements") or [],
        "evaluation_file": entry.get("evaluation_file"),
    }


def stage_unit(name: str, entry: dict[str, Any]) -> dict[str, Any]:
    bench = entry.get("benchmark_evaluation") or {}
    judgment = entry.get("quality_judgment") or {}
    det = entry.get("deterministic_checks") or {}
    rows = _finding_rows(bench.get("finding_results"))
    counts = _status_counts(rows)
    scores = [
        _score("coverage_score", bench.get("coverage_score"), f"Mandatory findings: {counts}." if rows else None),
        _score("strict_coverage_score", bench.get("strict_coverage_score"), "Share of mandatory findings fully covered."),
        _score("quality_overall", judgment.get("score"), judgment.get("reason")),
    ]
    if name == "verification":
        scores.append(_score("assessment_coverage", det.get("assessment_coverage"),
                             "Share of input findings the verification stage assessed."))
    return {
        "unit": name,
        "kind": "stage",
        "status": entry.get("status"),
        "counts": {k: v for k, v in det.items() if isinstance(v, (int, float, dict)) and not isinstance(v, bool)},
        "scores": [s for s in scores if s],
        "finding_results": rows,
        "evaluation_file": entry.get("evaluation_file"),
    }


def report_units(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The evaluation report, split into one result per unit."""
    units: dict[str, dict[str, Any]] = {}
    for entry in report.get("workers") or []:
        if entry.get("worker"):
            units[entry["worker"]] = worker_unit(entry)
    for name, entry in (report.get("stages") or {}).items():
        if isinstance(entry, dict):
            units[name] = stage_unit(name, entry)
    return units


def run_scores(units: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Aggregate scores for the whole run (shown on the experiment, comparable across runs)."""

    def values(kind: str, name: str) -> list[float]:
        return [
            s["value"] for u in units.values() if u["kind"] == kind
            for s in u["scores"] if s["name"] == name
        ]

    out = []
    for label, kind, name in (
        ("workers_mean_coverage", "worker", "coverage_score"),
        ("workers_mean_strict_coverage", "worker", "strict_coverage_score"),
        ("workers_mean_quality", "worker", "quality_overall"),
        ("stages_mean_coverage", "stage", "coverage_score"),
        ("stages_mean_quality", "stage", "quality_overall"),
    ):
        vals = values(kind, name)
        if vals:
            out.append({"name": label, "value": round(mean(vals), 4), "comment": f"Mean over {len(vals)} {kind}s."})
    all_cov = values("worker", "coverage_score") + values("stage", "coverage_score")
    if all_cov:
        out.append({"name": "overall_coverage", "value": round(mean(all_cov), 4),
                    "comment": "Mean coverage over every evaluated worker and stage."})
    out.append({"name": "units_evaluated", "value": float(len(units)), "comment": ", ".join(sorted(units))})
    return out


# --------------------------------------------------------------------------- 3. publish


def _evaluation_cls() -> Any:
    try:
        from langfuse import Evaluation
    except ImportError:  # older v3 releases
        from langfuse.experiment import Evaluation
    return Evaluation


def _run_prompt_versions(run_id: str) -> dict[str, str]:
    """``prompt:<name> -> version`` from the run's prompt_versions.json, written while it ran."""
    from edrak.core.prompts import run_prompt_metadata

    try:
        path = resolve_run_dir(run_id) / "prompt_versions.json"
        return run_prompt_metadata(json.loads(path.read_text(encoding="utf-8")))
    except Exception:  # noqa: BLE001 - older runs have no record
        return {}


def publish_report(
    client: Any,
    report: dict[str, Any],
    *,
    run_name: Optional[str] = None,
    trigger: str = "manual",
) -> Any:
    """Publish one evaluation report as an experiment run on the golden dataset."""
    Evaluation = _evaluation_cls()
    units = report_units(report)
    git = get_git_context()
    run_id = str(report.get("run_id") or "unknown")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    run_name = run_name or f"{run_id[:8]} {git['git_branch'][:30]}@{git['git_commit'][:7]} {stamp}"

    dataset = client.get_dataset(DATASET_NAME)
    if not hasattr(dataset, "run_experiment"):
        raise RuntimeError("This Langfuse SDK has no run_experiment; upgrade the langfuse package (v3).")

    def task(*, item: Any, **_: Any) -> dict[str, Any]:
        unit = (getattr(item, "input", None) or {}).get("unit")
        result = units.get(unit)
        if result is None:
            return {"unit": unit, "status": "not_evaluated",
                    "note": "This run's evaluation report has no result for this unit."}
        return result

    def golden_scores(*, output: Any, **_: Any) -> list[Any]:
        if not isinstance(output, dict):
            return []
        evals = [Evaluation(**s) for s in output.get("scores") or []]
        evals.append(Evaluation(name="evaluated", value=0.0 if output.get("status") == "not_evaluated" else 1.0,
                                data_type="BOOLEAN"))
        return evals

    def aggregate(*, item_results: Any, **_: Any) -> list[Any]:
        return [Evaluation(**s) for s in run_scores(units)]

    metadata = {
        "pipeline_run_id": run_id,
        "git_branch": git["git_branch"],
        "git_commit": git["git_commit"],
        "trigger": trigger,
        "evaluation_mode": str(report.get("evaluation_mode")),
        "ground_truth": str(report.get("ground_truth")),
        "report_path": str(report.get("output")),
        **_run_prompt_versions(run_id),
    }
    result = dataset.run_experiment(
        name=EXPERIMENT_NAME,
        run_name=run_name,
        description=f"Golden evaluation of pipeline run {run_id}",
        task=task,
        evaluators=[golden_scores],
        run_evaluators=[aggregate],
        max_concurrency=4,
        metadata=metadata,
    )
    client.flush()
    logger.info("Published golden evaluation of %s to Langfuse as '%s'", run_id, run_name)
    return result


# --------------------------------------------------------------------------- the pipeline


def run_pipeline(
    *,
    run_id: Optional[str] = None,
    report_path: Optional[Path] = None,
    reuse_report: bool = False,
    resume_from: Optional[str] = None,
    trigger: str = "manual",
    client: Any = None,
) -> dict[str, Any]:
    """Sync the golden dataset, evaluate a run (or load a report) and publish it to Langfuse."""
    if not _RUN_LOCK.acquire(blocking=False):
        raise RuntimeError("A golden evaluation is already running.")
    try:
        client = client or get_client()
        synced = sync_golden_dataset(client)
        if report_path is None:
            run_dir = resolve_run_dir(run_id)
            existing = REPORTS_DIR / run_dir.name / "run_evaluation_report.json"
            if reuse_report and existing.is_file():
                report_path = existing
            else:
                logger.info("Evaluating pipeline run %s against the golden dataset", run_dir.name)
                report = evaluate_run(run_dir, resume_from=resume_from)
        if report_path is not None:
            report = _read_json(Path(report_path))
        if not has_results(report):
            raise RuntimeError(
                f"Nothing to publish for run {report.get('run_id')}: the evaluation found no worker or "
                f"stage output ({'; '.join((report.get('errors') or [])[:3])})"
            )
        result = publish_report(client, report, trigger=trigger)
        out = {
            "synced_items": synced,
            "run_id": report.get("run_id"),
            "report_errors": report.get("errors") or [],
            "experiment_url": getattr(result, "experiment_url", None) or getattr(result, "dataset_run_url", None),
        }
        run_name = str(report.get("run_id") or "")
        if _SAFE_RUN_ID.match(run_name):
            try:
                mark_published(run_name, {**out, "trigger": trigger})
            except OSError as exc:  # the publish itself worked
                logger.warning("Could not write the published marker for %s: %s", run_name, exc)
        return out
    finally:
        _RUN_LOCK.release()


def is_running() -> bool:
    return _RUN_LOCK.locked()


def webhook_secret() -> Optional[str]:
    return os.getenv("EDRAK_LANGFUSE_WEBHOOK_SECRET") or None
