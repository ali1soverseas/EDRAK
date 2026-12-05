# feat/merged_agents — best agent from each version

Base: `feat/graphRag_version` (includes `feat/GraphRAG_version` + Ask Edrak chatbot work),
with `feat/optimized_version` merged in. Each agent/stage directory was taken whole from the
version that scored higher in `comparison_report.md` (Optimized vs GraphRAG, one run each).

| Component | Optimized | GraphRAG | Taken from |
|---|---:|---:|---|
| worker: competitor_intelligence | 0.463 | **0.535** | GraphRAG (+ optimized `discovery.py`, see below) |
| worker: market_intelligence | 0.498 | **0.623** | Optimized (team choice after the merge; the folder is identical to optimized_version, with its tests) |
| worker: internal_intelligence | **0.606** | 0.564 | GraphRAG (team choice: keeps the Graph RAG integration as built; the folder is identical to graphRag_version) |
| worker: customer_trends | 0.175 | 0.189 | Optimized (neither produced findings; optimized has the relevance filter, profile metrics and eval trace work) |
| stage: cross_signal | 0.664 | **0.701** | GraphRAG (+ optimized `CrossSignal/tracing.py`, used by run_manager) |
| stage: decision_analysis | **0.651** | 0.566 | Optimized |
| stage: verification | **0.610** | 0.517 | Optimized |

## Competitor knowledge base → graph (added after the merge)

The GraphRAG competitor agent now also reuses the competitor knowledge-base profiles, through the
graph: each verified profile fact is copied into Neo4j (shared `__public__` scope) after a build, and
the agent's existing `hybrid_retrieval` → `assess_coverage` steps read it with the run findings.
Official-site facts can cover a requirement; prices/plans/metrics known only from the profile are
re-checked; third-party and marketing claims only steer the search. SQLite stays the source of truth;
`scripts/sync_competitor_kb_to_graph.py` rebuilds the graph copy (run it once to backfill existing
profiles). Details: `backend/src/edrak/graph/README.md` → "Competitor knowledge base in the graph".

## Shared code decisions

- **`core/llm.py`**: GraphRAG version (Langfuse agent tags/auto-callbacks, OpenAI-compatible client for
  nvidia/ollama/openai), extended so optimized workers run unchanged: `num_predict`/`timeout` accepted as
  aliases of `max_tokens`/`timeout_seconds`; `DEFAULT_NUM_PREDICT`, `LONG_FORM_NUM_PREDICT`,
  `ollama_key`, `openai_key`, `NATIVE_BASE_URL` added; `get_structured` accepts `timeout`/`provider`/`max_tokens`.
- **`core/config.py`**: default `LLM_PROVIDER=nvidia` (GraphRAG). `OLLAMA_*` settings kept so
  `LLM_PROVIDER=ollama` still works. Internal retrieval thresholds are GraphRAG's, matching its internal agent: `RETRIEVAL_MIN_SCORE=0.30`, rerank cutoff 0.58 / max 12 / min 5.
- **Competitor discovery**: optimized `discovery.py` (superset API) so `knowledge/competitor_kb.py` and the
  entities API keep working; the research graph itself (hybrid retrieval → coverage → gap search) is GraphRAG's.
- **Stage artifacts**: both branches wrote `artifacts/runs/<id>/stages/<stage>/output.json` in different shapes.
  Orchestration now uses GraphRAG's wrapped shape (`{"status": ..., "cross_signal"|"decision_analysis": ...}`,
  folder `decision_analysis/`), which is what `Evaluation/generic/evaluator.py` and brief refresh both read.
  The manual cross-signal path in `run_manager.py` writes the same shape.
- **Brief revisions**: both branches created a `brief_revisions` table with different columns. Optimized's
  versioned table (`schema_v5.sql`) is canonical; GraphRAG's definition was removed from `schema_v3.sql`, and the
  `refresh-stage-results` endpoint now uses `save_revision` / `get_brief` from optimized.
  **Local dev databases created on graphRag_version already have the old table — delete `edrak.db` (or drop
  `brief_revisions`) before running.**
- **`core/profiles.py`**: GraphRAG version (GitLab + NVIDIA + `get_company_profile` / detailed JSON profiles)
  plus optimized's `get_demo_profile()`.

Shared `rag/` code stays as merged: retrieval is identical to GraphRAG; the indexer (from optimized) raises on an
embedding mismatch instead of silently dropping and recreating the collection.

## Tests removed (they tested agent versions that were not kept)

`backend/tests/test_competitor_curated_profiles.py`, `test_competitor_intelligence_gaps.py`,
`test_competitor_intelligence_tracing.py`, `test_competitor_intelligence_prompts.py` (optimized competitor graph),
`test_internal_conflicts.py`, `test_internal_intelligence_tracing.py` (optimized internal), `test_cross_signal_schema_instruction.py` (optimized cross-signal).
`tests/test_competitor_worker.py`, `tests/test_orchestration_cross_signal.py` are the
GraphRAG versions; `tests/test_decisionAnalysis.py`, `tests/test_market_worker.py` and `backend/tests/test_market_intelligence_tracing.py` are the optimized versions.

## Already broken before the merge (not introduced here)

- `rag/profile_bridge.py` imports `edrak.db.repositories.company_profiles`, which does not exist (optimized).
- `backend/tests/test_competitor_kb_profile.py`, `test_competitor_kb_startup.py` import `edrak.db.competitor_kb` (optimized).
- `tests/test_brief_pipeline.py` (`_levels_for`), `backend/tests/test_reported_pipeline_fixes.py`
  (`_ground_recommendation_numbers`) reference functions missing from optimized `DecisionAnalysis/nodes.py`.
- `backend/tests/test_contracts.py` imports `contracts.worker.WorkerOutcome` (missing on both branches).

## Before trusting the picks

The comparison is a single run per version (`comparison_config.json` recommends 5), and several gaps are small
(internal 0.04, cross-signal 0.04). Re-run the evaluation on this branch and compare it with both parents.
