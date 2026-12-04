"""Nightly golden evaluation of EDRAK pipeline runs, published to Langfuse.

Every night (02:00 Africa/Cairo by default) this DAG:

1. ``find_new_runs``: lists finished runs from the last few days that are not in Langfuse yet
   (``golden_langfuse.pending_runs``). Nights with nothing new stop here.
2. ``sync_golden``: creates/updates the Langfuse dataset ``edrak-golden-evaluation``.
3. ``evaluate_run``: judges each run against the golden dataset (one mapped task per run, one at a
   time, retried on failure). An existing report is reused, so a retry never pays twice.
4. ``publish``: sends each report to Langfuse as a run of the "EDRAK golden evaluation" experiment
   and marks the run as published.

The tasks run EDRAK's own CLI (``Evaluation/run_golden_langfuse.py``) with a separate Python
environment that has EDRAK's evaluation dependencies, so they never clash with Airflow's own.

Trigger it by hand from the Airflow UI ("Trigger DAG w/ config") with ``{"run_id": "<id>"}`` to
evaluate one specific run, or ``{"rejudge": true}`` to judge again even if a report exists.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import timedelta
from typing import Any

import pendulum
from airflow.decorators import dag, task
from airflow.exceptions import AirflowSkipException
from airflow.models.param import Param

EDRAK_HOME = os.getenv("EDRAK_HOME", "/opt/edrak")
EDRAK_PYTHON = os.getenv("EDRAK_PYTHON", "/opt/airflow/edrak-venv/bin/python")
CLI = "Evaluation/run_golden_langfuse.py"
SCHEDULE = os.getenv("EDRAK_EVAL_SCHEDULE", "0 2 * * *")
TIMEZONE = os.getenv("EDRAK_EVAL_TIMEZONE", "Africa/Cairo")


def run_cli(*args: str) -> Any:
    """Run one step of the CLI, stream its output to the task log and return its last JSON line."""
    cmd = [EDRAK_PYTHON, CLI, *args]
    print("$", " ".join(cmd), flush=True)
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONPATH": os.path.join(EDRAK_HOME, "backend", "src")}
    proc = subprocess.Popen(
        cmd, cwd=EDRAK_HOME, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
    )
    last = ""
    assert proc.stdout is not None
    for line in proc.stdout:
        print(line, end="", flush=True)
        if line.strip():
            last = line.strip()
    if proc.wait() != 0:
        raise RuntimeError(f"{' '.join(args)} failed with exit code {proc.returncode}")
    try:
        return json.loads(last)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Expected a JSON line from the CLI, got: {last!r}") from exc


@dag(
    dag_id="edrak_golden_evaluation",
    description="Nightly golden evaluation of finished EDRAK runs, published to Langfuse",
    schedule=SCHEDULE,
    start_date=pendulum.datetime(2026, 12, 1, tz=TIMEZONE),
    catchup=False,  # if the PC was off, only the latest missed night runs; it still finds every pending run
    max_active_runs=1,
    default_args={
        "owner": "edrak",
        "retries": 2,
        "retry_delay": timedelta(minutes=10),
    },
    params={
        "run_id": Param(None, type=["null", "string"], description="Evaluate only this run (folder name under artifacts/runs)."),
        "since_days": Param(float(os.getenv("EDRAK_EVAL_SINCE_DAYS", "3")), type="number",
                            description="Only runs finished within this many days."),
        "limit": Param(int(os.getenv("EDRAK_EVAL_MAX_RUNS", "5")), type="integer", minimum=1,
                       description="At most this many runs per night (judge cost)."),
        "rejudge": Param(False, type="boolean", description="Judge again even if a report already exists."),
    },
    tags=["edrak", "evaluation", "langfuse"],
)
def edrak_golden_evaluation():
    @task
    def find_new_runs(params: dict | None = None) -> list[str]:
        params = params or {}
        if params.get("run_id"):
            return [params["run_id"]]
        runs = run_cli("--list-pending", "--since-days", str(params.get("since_days", 3)),
                       "--limit", str(params.get("limit", 5)))
        print(f"Runs to evaluate: {runs or 'none'}")
        return runs

    @task
    def sync_golden(runs: list[str]) -> list[str]:
        if not runs:
            raise AirflowSkipException("No new finished runs to evaluate tonight.")
        run_cli("--sync-only")
        return runs

    @task(max_active_tis_per_dag=1, execution_timeout=timedelta(hours=3), retries=1)
    def evaluate_run(pipeline_run: str, params: dict | None = None) -> str:
        # "run_id" is reserved in Airflow (the DAG run's own id), hence "pipeline_run".
        args = ["--evaluate-only", "--run-id", pipeline_run]
        if (params or {}).get("rejudge"):
            args.append("--rejudge")
        return run_cli(*args)["run_id"]

    @task(retries=3, retry_delay=timedelta(minutes=5))
    def publish(pipeline_run: str) -> str | None:
        info = run_cli("--publish-only", "--run-id", pipeline_run, "--trigger", "airflow_nightly")
        print(f"Published {pipeline_run}: {info.get('experiment_url')}")
        return info.get("experiment_url")

    runs = sync_golden(find_new_runs())
    publish.expand(pipeline_run=evaluate_run.expand(pipeline_run=runs))


edrak_golden_evaluation()
