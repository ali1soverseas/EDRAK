# Running the EDRAK golden evaluation from Langfuse

How to start the golden-dataset evaluation with the **Run** button in Langfuse and see the scores
there. The pipeline uploads the golden dataset, judges one pipeline run with
`Evaluation/generic/evaluator.py`, and publishes the scores as an experiment run on the dataset
`edrak-golden-evaluation`.

> **Automatic nightly evaluation:** with Airflow running (`docker-compose.airflow.yml`), every
> finished analysis is evaluated and published at 02:00 without pressing anything. See
> `documents/AIRFLOW_NIGHTLY_EVALUATION.md`. The button below is then only needed to evaluate
> something right away.

## One-time setup (already done)

1. **Langfuse runs in Docker** (`edrak-langfuse-web`, worker, postgres, clickhouse, redis, minio)
   at http://localhost:3000. The web container has
   `LANGFUSE_WEBHOOK_WHITELISTED_HOST=host.docker.internal`, so it may call the EDRAK API on this PC.
   Check: `docker exec edrak-langfuse-web printenv LANGFUSE_WEBHOOK_WHITELISTED_HOST`
2. **`.env`** in the project root contains:
   ```
   LANGFUSE_ENABLED=true
   LANGFUSE_PUBLIC_KEY=pk-lf-...
   LANGFUSE_SECRET_KEY=sk-lf-...
   LANGFUSE_HOST=http://localhost:3000
   EDRAK_LANGFUSE_WEBHOOK_SECRET=lf-whsec_...
   ```
3. **Webhook in Langfuse**: Experiments → Run experiment → via Webhook → ⚙
   - URL: `http://host.docker.internal/api/evaluation/langfuse/trigger`
     (no port: Langfuse only allows ports 80 and 443, so the evaluation server runs on port 80)
   - Default config: `{"run_id": "latest"}`
   - Sign requests: on. The secret is shown once when you save; it goes into
     `EDRAK_LANGFUSE_WEBHOOK_SECRET`.
4. **Code**: both patches committed on `feat/Unified_version`:
   `langfuse_golden_evaluation.patch` and `golden_latest_finished_run.patch`.

## Each time you want an evaluation

1. **Have a finished run.** Run an analysis in the EDRAK app (API on port 8000) and let it finish,
   stages included. `latest` only picks runs that have
   `artifacts/runs/<run_id>/stages/decision_analysis/output.json`.
2. **Check Langfuse is up**: open http://localhost:3000.
3. **Start the evaluation server** in its own PowerShell window:
   ```powershell
   cd "C:\Users\GIGA BYIT\Downloads\EDRAK_merged_agents\EDRAK"
   $env:PYTHONPATH="backend/src"
   .venv\Scripts\python.exe -m uvicorn edrak.main:app --host 0.0.0.0 --port 80
   ```
   Wait for `Uvicorn running on http://0.0.0.0:80`.
4. **Press Run** in Langfuse: Experiments → Run experiment → via Webhook → dataset
   `edrak-golden-evaluation` → **Run**. To change what gets evaluated, click the ⚙ first:

   | Config | Effect |
   |---|---|
   | `{"run_id": "latest"}` | Judge the newest finished run (default) |
   | `{"run_id": "<run_id>"}` | Judge that run |
   | `{"run_id": "<run_id>", "reuse_report": true}` | Publish that run's existing report without judging again (seconds) |
   | `{"run_id": "<run_id>", "resume_from": "<worker or stage>"}` | Resume an interrupted evaluation |

   The server window shows `"POST /api/evaluation/langfuse/trigger HTTP/1.1" 202 Accepted`.
5. **Wait for it to finish.** Open http://localhost/api/evaluation/langfuse/status and refresh:
   `running` → `completed` (or `failed` with the reason). A full judge takes roughly 20–40 minutes.
   Keep the port-80 window open until then.
6. **View the results** in Langfuse: Experiments (or Datasets → `edrak-golden-evaluation`).
   - The run row shows the averages: `overall_coverage`, `workers_mean_coverage`,
     `workers_mean_strict_coverage`, `workers_mean_quality`, `stages_mean_coverage`, `stages_mean_quality`.
   - Open the run for one row per unit (4 workers and 3 stages) with `coverage_score`,
     `strict_coverage_score`, `quality_*`, `evidence_reference_rate`, `scope_policy_pass` and the rest.
   - Click a row: the output holds the per-finding verdicts, limitations and recommended
     enhancements; the expected output holds the golden mandatory findings.

   The same report is also saved to
   `Evaluation/run_evaluations/<run_id>/run_evaluation_report.json`.
7. **Stop the evaluation server** with **Ctrl+C** when you're done. It is a server, so it keeps
   running and waiting for the next Run until you stop it. The normal app on port 8000 is not affected.

## Two API servers

| Port | Purpose |
|---|---|
| 8000 | Normal EDRAK app (frontend, analyses) |
| 80 | Only for the Langfuse Run button; start it when you want to evaluate |

## Without the button (terminal / CI)

Same pipeline, no port-80 server needed:

```powershell
$env:PYTHONPATH="backend/src"
.venv\Scripts\python.exe Evaluation/run_golden_langfuse.py                       # newest finished run
.venv\Scripts\python.exe Evaluation/run_golden_langfuse.py --run-id <run_id>
.venv\Scripts\python.exe Evaluation/run_golden_langfuse.py --report Evaluation/run_evaluations/<run_id>/run_evaluation_report.json
.venv\Scripts\python.exe Evaluation/run_golden_langfuse.py --sync-only          # only update the dataset
```

## Prompt versions

Every prompt EDRAK sends to a model is registered in `backend/src/edrak/core/prompts.py` under a
stable name, such as `orchestration/planner` or `company-research/fact-extraction`. With Langfuse
active, the app reads each prompt from **Prompts** in Langfuse (the version with the `production`
label) and falls back to the text in the code when Langfuse is off, unreachable, or has no such
prompt. Nothing breaks when a prompt is missing; it logs once and uses the code.

**First time, or after changing a prompt in the code:**

```powershell
.venv\Scripts\python scripts\push_prompts_to_langfuse.py --dry-run
.venv\Scripts\python scripts\push_prompts_to_langfuse.py
```

The script creates version 1 of each prompt Langfuse does not have and, when the code text
differs from the `production` version, adds a new version and moves the label to it. Use
`--only-missing` to keep edits made in the Langfuse UI, and `--name <prompt>` for one prompt.
Run it again and every prompt shows as unchanged.

**Trying a new version:** edit the prompt in Langfuse and save it as a new version. Give it the
`production` label to serve it; the app picks it up within `LANGFUSE_PROMPT_CACHE_TTL_S` seconds
(60 by default), with no restart. Move the label back to roll back. Keep the `{{variables}}`
the code version has; a template that does not compile falls back to the code.

**Where it shows:**

- Each generation in a trace is linked to its prompt: the generation shows the prompt name and
  version, and the prompt's page in Langfuse lists the generations of each version, with their
  latency, cost and scores.
- Each generation's metadata has `prompt_name`, `prompt_version`, `prompt_label` and
  `prompt_source` (`langfuse`, or `code_default` when the code text was sent). When one call
  uses two prompts, `prompts` lists both.
- Each pipeline run writes `artifacts/runs/<run_id>/prompt_versions.json`, and the golden
  evaluation adds `prompt:<name> = <version>` to the experiment run's metadata, so evaluation runs
  can be compared by prompt version. The verification and worker experiments in
  `evaluation/langfuse_runner.py` record the versions live at the time they run.

| Setting | Default | Meaning |
|---|---|---|
| `LANGFUSE_PROMPTS_ENABLED` | `true` | Read prompts from Langfuse while Langfuse is active |
| `LANGFUSE_PROMPT_LABEL` | `production` | The label whose version is served |
| `LANGFUSE_PROMPT_CACHE_TTL_S` | `60` | Seconds a fetched prompt, or a failed fetch, is kept |
| `LANGFUSE_PROMPT_FETCH_TIMEOUT_S` | `2` | Timeout of one prompt fetch |

To register a new prompt: call `register_prompt("<area>/<name>", TEXT)` next to the text (add
`python_format=True` if it uses `str.format` placeholders), send `get_prompt("<area>/<name>",
**variables).text` instead of the constant, add the module to `PROMPT_MODULES` if it is new, and
run the push script.

## Troubleshooting

| What you see | Cause and fix |
|---|---|
| Langfuse: "Only ports 80 and 443 are allowed" | Remove `:8000` from the URL; run the evaluation server on port 80 |
| Langfuse: 401 | Secret mismatch. ⚙ → Sign requests off, Save, on, Save; copy the new secret into `.env`; restart the port-80 server. A leftover `$env:EDRAK_LANGFUSE_WEBHOOK_SECRET` in the window overrides `.env`: run `Remove-Item Env:EDRAK_LANGFUSE_WEBHOOK_SECRET` |
| Langfuse: 503 | The server has no secret. Check `.env`, or set `$env:EDRAK_LANGFUSE_WEBHOOK_SECRET="lf-whsec_..."` before starting |
| Langfuse: 409 | An evaluation is already running; wait for it |
| Status `failed`: "No finished pipeline run" | No completed analysis yet. Run one, or pass a `run_id` |
| Status `failed`: "Nothing to publish" | The chosen run has no worker or stage output (unfinished). Pick a finished run |
| uvicorn: "only one usage of each socket address" | An old port-80 server is still running. Ctrl+C it, or `netstat -ano \| findstr ":80 "` then `Stop-Process -Id <PID>` (only if it's python) |
| Docker: "container name ... already in use" | The compose command was run from another folder. Run it from the project folder with `-p <project>` (the `com.docker.compose.project` label of `edrak-langfuse-web`) |
| A prompt shows `prompt_source: code_default` | Langfuse has no `production` version of it: run `scripts/push_prompts_to_langfuse.py`. The app logs `Prompt '<name>': using the default from the code (...)` once with the reason |
| "Loading weights" / HF_TOKEN warning | Harmless: the evaluator's local embedding model. Set `HF_TOKEN` in `.env` to silence it |

## Notes

- `latest` skips analyses that are still running or stopped early.
- Every run is tagged with the pipeline run id, git branch and commit, and the trigger
  (`langfuse_ui`, `manual` or `airflow_nightly`), so runs can be compared over time in Langfuse.
- After a report is published, `langfuse_published.json` is written next to it. The nightly
  Airflow job skips runs that have it, so a run published from the button is not published again.
- Langfuse's own Evaluators section is not used: the golden evaluator needs packages, network
  access and minutes of runtime, which Langfuse code evaluators do not allow (standard library
  only, no network, 2 s limit). It runs in EDRAK, and Langfuse stores and shows the results.
- The old `run_langfuse_eval.py --dataset combined` worker experiment always scores 1.0; use this
  pipeline for worker scores.
