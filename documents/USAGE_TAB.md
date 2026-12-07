# The Usage tab

`/usage` in the web app is EDRAK's own view of what Langfuse records: what the analyses cost, how fast and reliable the agents are, and whether the briefs were worth it. It is written for two readers:

- **Business:** spend, cost per run, delivered rate and brief quality, explained in plain words.
- **Engineers:** a first look at a run (per-agent timeline, every LLM call, prompt versions, failures) before opening Langfuse.

It is not a Langfuse embed. The backend reads Langfuse's public API and joins it with EDRAK's own database:

- Langfuse supplies cost, tokens, latency, models, agents, errors and prompt versions.
- EDRAK's database supplies the analysis title and use case, run status, real duration (review waiting time left out), workers, sources, the brief, and the quality scores from `evaluation/run.py`.

On top of that join, the backend generates plain-language insights.

## Connecting a Langfuse instance

The Usage tab reads with the same keys tracing already uses. In `.env`:

```env
LANGFUSE_ENABLED=true
LANGFUSE_HOST=https://cloud.langfuse.com       # Langfuse Cloud (EU); https://us.cloud.langfuse.com for US,
                                               # or http://<machine>:3000 for a self-hosted instance
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_UI_URL=                               # optional: where browsers open "Open in Langfuse", if not LANGFUSE_HOST
```

The variable is `LANGFUSE_HOST`. Langfuse's own snippets call it `LANGFUSE_BASE_URL`, which EDRAK does not read.

To fill Prompt Management, run `scripts/push_prompts_to_langfuse.py` once against the new project.

Then restart the backend. The badge on the page shows the connection state:

| Badge | What it means |
|---|---|
| **Live from Langfuse** | Connected. |
| **Waiting for Langfuse** | The keys or `LANGFUSE_ENABLED` are not set. |
| **Langfuse unreachable** | EDRAK cannot reach the host. |
| **Langfuse keys rejected** | Langfuse answered 401 or 403. |

Until Langfuse is connected, the page still shows run counts, delivered rate, durations and quality from EDRAK's database. Cost, token and speed figures read "Waiting for Langfuse"; they never show as 0.

**Only new runs are fully attributed.** Data from before this branch has two gaps:

- Pipeline traces already carry `user_id = workspace_id`, so past runs show up.
- Chat, company research, competitor-KB builds and profile import only carry the workspace from this branch on, so their older traces are not shown.

## Prices

Langfuse only prices models that have a price in **Langfuse → Settings → Models**. The default `nvidia/nemotron-…` and `gpt-oss:120b` have none there, so:

1. **Best:** add the model prices in Langfuse. Costs then show as exact.
2. **Fallback:** EDRAK estimates from tokens using `backend/src/edrak/usage/pricing.yaml`, or env overrides such as `LLM_PRICE_<MODEL>_INPUT_PER_MILLION`. These figures show with **≈**.
3. A model in neither place is **unpriced**. Its cost is left out, never counted as $0. The page then says which model needs a price.

## How the data maps

| On the page | Source |
|---|---|
| A run | Langfuse **session** `session_id = request_id`. A run that pauses for review and resumes has two traces in the session. |
| Agent | generation `metadata.agent`, else the trace's `agent:<x>` tag |
| Feature | generation `metadata.feature`: `pipeline`, `chat`, `company_research`, `competitor_kb`, `profile_import`, … |
| Workspace scoping | every Langfuse query filters `userId = workspace_id` |
| Cost | `calculatedTotalCost` / `costDetails.total`, else the price-list estimate, else unpriced |
| Quality | `run_evaluations` in SQLite; also mirrored to Langfuse as session scores |
| Duration | `runs.started_at → completed_at` minus resolved review waits |

## Changes to the existing Langfuse code

These are small and additive:

- `core/observability.py`: new `set/get_current_workspace()` and `set/get_current_feature()` context variables.
- `core/llm.py`: every model's metadata now carries `langfuse_user_id` (the workspace) and `feature`.
- `core/observability.py`: `set_current_workspace()` / `set_current_session_id()` also set Langfuse's `user_id` / `session_id` with `propagate_attributes`, and the model factories re-apply them (`refresh_trace_attributes()`). The metadata keys alone only reach Langfuse when the model is the root of the LangChain run. Chat, guardrails and every prompt chain run the model *inside* a chain, so without this their calls had no workspace and never showed on the Usage tab. The re-apply is needed because the FastAPI OpenTelemetry instrumentation detaches the dependency span context (where the workspace is set) before the endpoint runs.
- `api/deps.py`: the signed-in request sets the workspace and a feature from its API path. Background jobs set their own:
  - the run manager
  - competitor KB builds
  - company research, which also gets a `research-<id>` session
- `evaluation/run.py`: scores are sent with `session_id=request_id`. They used `trace_id=request_id` before, which matched no trace, so they were orphaned.

## Endpoints

All are signed-in only and scoped to the session's workspace. Where `range` is accepted, it is one of `24h`, `7d`, `30d` or `90d`.

| Endpoint | Returns |
|---|---|
| `GET /api/usage/status` | connection state |
| `GET /api/usage/overview?range=` | KPIs with period deltas, time series, insights, breakdowns by agent, model, feature and prompt, quality, cost coverage |
| `GET /api/usage/runs?range=&sort=&status=&page=` | the runs table |
| `GET /api/usage/runs/{request_id}` | per-agent timeline, every LLM call (truncated input and output), scores, Langfuse links |

## Which Langfuse APIs it reads

Langfuse Cloud removed the v3 read APIs (`/api/public/traces`, `/observations`, `/sessions`, `/scores`, `/metrics/daily`) on 2026-11-16; they answer `410 Gone`. The reader uses:

| Data | Endpoint |
|---|---|
| LLM calls, and traces rebuilt from them (grouped by `traceId`, cost summed) | `GET /api/public/v2/observations?userId=…&fromStartTime=…&toStartTime=…&fields=…` (cursor paging, 1,000 rows a page) |
| One run (session) | the same, with `sessionId=…` and the `io` field group |
| Scores of a run | `GET /api/public/v3/scores?sessionId=…&fields=details,subject` |
| Connection check | `GET /api/public/projects` |

A server without the v2 API (an older self-hosted Langfuse) answers 404 there, and the reader falls back to the old routes automatically.

In v2 rows `totalCost` is the call's cost and `totalPrice` is the model's unit price; only `totalCost` is read. Token counts come from `inputUsage` / `outputUsage`, which include reasoning tokens (`output_reasoning`, billed as output) and cache reads.

Langfuse reads are cached for 60 s and capped at 20,000 calls per window. The page says when that cap is hit.

## Demo mode

`USAGE_DEMO=true` serves a generated 90-day history shaped like real Langfuse API responses, so the page can be developed and reviewed without Langfuse. The page then shows a **Demo data** badge.

Never turn it on in production.

## Code

- **Backend:** `backend/src/edrak/usage/`
  - `langfuse_reader.py`, `normalize.py`, `pricing.py`, `local.py`, `service.py`, `demo.py`
  - routes in `api/routers/usage.py`
  - tests in `tests/test_usage.py`
- **Frontend:**
  - `frontend/src/pages/Usage.tsx`, `UsageRun.tsx`
  - `components/usage/`
  - `lib/usage.ts` (tests in `lib/usage.test.ts`)
  - `styles/usage.css`
