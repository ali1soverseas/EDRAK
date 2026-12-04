# Golden evaluation in Langfuse

The golden-dataset evaluation (`Evaluation/generic/evaluator.py`) runs as one fixed pipeline that
you start from a button in Langfuse:

1. **Upload** `Evaluation/golden/combined_golden_dataset.json` to the Langfuse dataset
   `edrak-golden-evaluation`: one item per unit (4 workers + verification, cross_signal,
   decision_analysis), with the unit's goal and requirements as input and its mandatory findings
   as expected output. Items are upserted by a fixed id, so every trigger updates them in place.
2. **Evaluate** a pipeline run in `artifacts/runs/<run_id>` with the golden evaluator (DeepEval
   G-Eval judge + second pass). This writes the usual
   `Evaluation/run_evaluations/<run_id>/run_evaluation_report.json`.
3. **Publish** the result as one run of the experiment *EDRAK golden evaluation* on that dataset.

Code: `backend/src/edrak/evaluation/golden_langfuse.py` (pipeline),
`backend/src/edrak/api/routers/langfuse_eval.py` (webhook), `Evaluation/run_golden_langfuse.py` (CLI).

## What you see in Langfuse

**Datasets → edrak-golden-evaluation → Runs**: one row per evaluation run, with these run-level
scores (compare runs and branches over time):

| Score | Meaning |
|---|---|
| `workers_mean_coverage`, `workers_mean_strict_coverage` | Mean golden coverage over the 4 workers |
| `workers_mean_quality` | Mean judge quality (relevancy, correctness, faithfulness, completeness) |
| `stages_mean_coverage`, `stages_mean_quality` | Same for verification, cross_signal, decision_analysis |
| `overall_coverage` | Mean coverage over all 7 units |
| `units_evaluated` | How many units the report contained |

Open a run to see one row per unit (the same table as the HTML report):

| Score | Units |
|---|---|
| `coverage_score`, `strict_coverage_score` | all |
| `quality_overall` | all |
| `quality_relevancy`, `quality_correctness`, `quality_faithfulness`, `quality_completeness` | workers |
| `evidence_reference_rate`, `reference_resolution_rate`, `findings_with_unsupported_numbers`, `scope_policy_pass` | workers |
| `assessment_coverage` | verification |
| `evaluated` | all (0 when the report had no result for the unit) |

Each row's **output** holds the per-finding verdicts (status, score, judge reason, criterion
scores), limitations and recommended enhancements; **expected output** holds the golden mandatory
findings. Metrics the judge could not score are left out rather than sent as 0. Each run is
tagged with the pipeline run id, git branch and commit, and the trigger (`langfuse_ui`, `manual`, `ci`).

## One-time setup

1. **EDRAK `.env`**
   ```
   LANGFUSE_ENABLED=true
   LANGFUSE_PUBLIC_KEY=pk-lf-...
   LANGFUSE_SECRET_KEY=sk-lf-...
   LANGFUSE_HOST=http://localhost:3000
   EDRAK_LANGFUSE_WEBHOOK_SECRET=<the signing secret from step 4>
   ```
   The judge also needs its usual OpenAI settings (same as running the evaluator by hand).

2. **Langfuse stack.** `docker-compose.langfuse.yml` now lets the Langfuse container reach the API
   on your machine (`host.docker.internal`, whitelisted with `LANGFUSE_WEBHOOK_WHITELISTED_HOST`).
   Recreate it: `docker compose -f docker-compose.langfuse.yml up -d`.

3. **Create the dataset** once (later triggers keep it in sync):
   ```
   python Evaluation/run_golden_langfuse.py --sync-only
   ```

4. **Add the button.** In Langfuse open *Datasets → edrak-golden-evaluation → Run experiment →
   Remote experiment* (called *Custom experiment / Set up remote experiment* in some versions) and set:
   - URL: `http://host.docker.internal:8000/api/evaluation/langfuse/trigger`
   - Default payload: `{"run_id": "latest", "reuse_report": false}`
   - Enable request signing, and copy the signing secret into `EDRAK_LANGFUSE_WEBHOOK_SECRET`.

5. **Run the API reachable from Docker**:
   `python -m uvicorn edrak.main:app --host 0.0.0.0 --port 8000`.
   With `--host 127.0.0.1` the Langfuse container may not reach it.

## Running it

**From Langfuse**: *Run experiment* → your remote experiment → edit the payload if needed → *Run*.
The API answers 202 at once and works in the background; the judge takes several minutes. The new
run appears under the dataset's Runs when it finishes. Progress and errors:
`GET http://localhost:8000/api/evaluation/langfuse/status` and the API log.

Payload options:

| Key | Default | Effect |
|---|---|---|
| `run_id` | `"latest"` | Folder under `artifacts/runs/`; `latest` = newest finished run (has `stages/decision_analysis/output.json`), so analyses still running are skipped |
| `reuse_report` | `false` | `true`: publish the run's existing report without judging again |
| `resume_from` | `null` | Resume an interrupted evaluation from a worker or stage |

Only one evaluation runs at a time; a second trigger gets 409.

**From a terminal / CI** (same pipeline):
```
python Evaluation/run_golden_langfuse.py                       # newest run
python Evaluation/run_golden_langfuse.py --run-id <run_id>
python Evaluation/run_golden_langfuse.py --report Evaluation/run_evaluations/<run_id>/run_evaluation_report.json
python Evaluation/run_golden_langfuse.py --trigger ci
```
`--report` publishes an existing report, which is the quickest way to put past runs on the dashboard.

## What it does not do

The button evaluates a pipeline run that already exists; it does not start a new analysis.
A full run takes hours (the competitor worker alone can) and stops for human review, so start the
analysis in the app as usual, then press the button. A trigger that starts a run and evaluates it
when it completes could be added on top of `run_manager`.

The old `edrak-combined-golden` dataset and `run_langfuse_eval.py --dataset combined` are separate:
that worker experiment does not run the agents and always scores 1.0, so use this pipeline for
worker scores.

## Security

The webhook has no user session (Langfuse cannot log in), so it relies on the signature: calls
without a valid `x-langfuse-signature` (HMAC-SHA256 of `"<t>.<body>"`, at most 5 minutes old) get
401, and the route refuses everything (503) when `EDRAK_LANGFUSE_WEBHOOK_SECRET` is unset. Only
`EDRAK_LANGFUSE_WEBHOOK_ALLOW_UNSIGNED=true` lifts that, for local testing only. Only the three
payload keys above are accepted and `run_id` must be a plain folder name.
