# Nightly golden evaluation with Airflow

Airflow runs the golden evaluation every night by itself. Nobody has to open Langfuse or press Run:
in the morning, yesterday's finished analyses are already scored in Langfuse
(Datasets → `edrak-golden-evaluation` / Experiments), next to all earlier runs.

The Langfuse **Run** button (webhook) still works for "evaluate now". Both paths use the same code
and mark each run as published, so a run is never judged or published twice.

## What runs each night

DAG `edrak_golden_evaluation` (`airflow-jobs/dags/edrak_golden_evaluation.py`), 02:00 Africa/Cairo:

| Task | What it does |
|---|---|
| `find_new_runs` | Lists finished runs (they have `stages/decision_analysis/output.json`) from the last 3 days that are not published yet. At most 5 per night, newest kept. If there are none, the rest is skipped. |
| `sync_golden` | Creates/updates the Langfuse dataset from `Evaluation/golden/combined_golden_dataset.json` |
| `evaluate_run` | One task per run, one at a time: judges it with `Evaluation/generic/evaluator.py` and writes `Evaluation/run_evaluations/<run_id>/run_evaluation_report.json`. Retried once; an existing report is reused, so a retry doesn't pay for the judge twice |
| `publish` | Sends the report to Langfuse as a run of the *EDRAK golden evaluation* experiment (trigger `airflow_nightly`) and writes `langfuse_published.json` next to the report. Retried 3 times |

Each task calls the CLI (`Evaluation/run_golden_langfuse.py --list-pending / --evaluate-only /
--publish-only`) with a separate Python environment inside the image, so EDRAK's packages never
clash with Airflow's.

## Setup (once)

Requirements: Docker Desktop running, Langfuse up (`docker-compose.langfuse.yml`), and the usual
`.env` in the project root (Langfuse keys, the judge's OpenAI key).

```powershell
cd "C:\Users\GIGA BYIT\Downloads\EDRAK_merged_agents\EDRAK"
docker compose -f docker-compose.airflow.yml up -d --build
```

The first build takes a while (it installs the evaluation packages, including CPU PyTorch). Then:

- Airflow UI: http://localhost:8081, user `admin`, password `admin`. Change them with
  `AIRFLOW_ADMIN_USER` / `AIRFLOW_ADMIN_PASSWORD` in `.env` before the first start.
- The DAG `edrak_golden_evaluation` is on (not paused) and runs at 02:00.

Optional settings in `.env` (picked up on `docker compose ... up -d`):

| Variable | Default | Meaning |
|---|---|---|
| `EDRAK_EVAL_SCHEDULE` | `0 2 * * *` | Cron, in Africa/Cairo time |
| `EDRAK_EVAL_SINCE_DAYS` | `3` | Only runs finished this recently |
| `EDRAK_EVAL_MAX_RUNS` | `5` | Most runs judged per night |
| `AIRFLOW_LANGFUSE_HOST` | `http://host.docker.internal:3000` | Langfuse as seen from the container |

The containers use `host.docker.internal` for Langfuse because `localhost` inside a container is the
container itself; `LANGFUSE_HOST` in `.env` stays `http://localhost:3000` for everything else.

## Using it

- **Nothing to do** for the nightly run. Your PC and Docker must be on at 02:00. If they were off,
  Airflow runs the missed night once when it starts again, and that run picks up every pending run
  from the last 3 days.
- **Run now**: Airflow UI → `edrak_golden_evaluation` → Trigger DAG (▶).
- **One specific run**: Trigger DAG w/ config → `{"run_id": "<run_id>"}`. Add `"rejudge": true` to
  judge again even if a report exists.
- **Logs**: click a task square in the Grid view → Logs. `evaluate_run` shows the evaluator's output live.
- **Pause**: toggle the DAG off in the UI.

## Stopping and removing

```powershell
docker compose -f docker-compose.airflow.yml down        # stop, keep history
docker compose -f docker-compose.airflow.yml down -v     # also delete Airflow's database and logs
```

Neither touches your reports, run folders or Langfuse.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `find_new_runs` returns `[]` every night | No finished analysis in the last 3 days, or they are already published. Trigger with `{"run_id": ...}` to force one |
| `publish` fails: Langfuse disabled / connection refused | Langfuse isn't up, or `.env` lacks `LANGFUSE_ENABLED=true` and the keys |
| `evaluate_run` fails on the judge | The judge's `OPENAI_API_KEY` (and model settings) in `.env`; it retries once automatically |
| Port 8081 in use | Change `127.0.0.1:8081:8080` in `docker-compose.airflow.yml` |
| Run labels say `unknown-branch` | git couldn't read the mounted repo; harmless. Set `GIT_BRANCH`/`GIT_COMMIT` in the compose environment if you want them |
