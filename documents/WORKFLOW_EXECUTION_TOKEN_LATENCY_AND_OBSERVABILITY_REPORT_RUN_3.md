# EDRAK Workflow Execution, Token Usage, Latency & Observability Report (Run 3)

**Document Version:** 1.0.0  
**Environment:** Local (`EDRAK 2.0.0`, Langfuse 4.80.0)  
**Analyzed Run Session ID:** `7943eddb-2234-4e0a-afc5-4cc15fe9f30e`  
**Prior Run Session ID:** `4ba35a5a1724f49105226426d68cb9da`  
**Execution Timestamp:** `2026-11-29 17:10:41` $\to$ `17:38:08` UTC  
**Configured LLM Model:** `nvidia/nemotron-3.5-super-vl-120b-a12b` via NVIDIA NIM API (`https://integrate.api.nvidia.com/v1`)  

The requested id `nvidia/nemotron-3.5-super-vl-120b` returns HTTP 404 from NIM. The catalog id above is the 120B Nemotron Super model NIM accepts, and it is the same model id used in Run 2.

---

## 1. Executive Summary

This report is the post-run analysis of EDRAK competitive-intelligence session **`7943eddb-2234-4e0a-afc5-4cc15fe9f30e`**. The brief was: what AMD, Google, Intel, AWS, Broadcom, and Cisco Systems are doing, and what that means for NVIDIA. Figures below come from Langfuse observations on that session and from `artifacts/runs/7943eddb-2234-4e0a-afc5-4cc15fe9f30e.json`.

1. **Token consumption:** 275,158 tokens (90,867 input, 184,291 output). 146,846 of the output tokens are reasoning tokens.
2. **Latency:** 1,876.29 s of LLM latency across 45 generations. Wall clock for the process was 27 min 26 s.
3. **Tool invocations:** 8 tool spans (`tool_serper` 5, `tool_newsapi` 2, `tool_web_search` 1).
4. **Outcome:** Run status `completed`. 35 findings, 32 evidence records, 6 cross-signals. Decision analysis status `completed` with 3 opportunities, 4 risks, 5 recommended actions, 3 options, and 6 decision questions. The `question_recommendations` list is empty, so the console summary printed 0 recommendations.
5. **Observability:** Langfuse session id matches the request id. Generations are attributed by walking each `ChatOpenAI` span up to the worker node (`task_executor`, `final_report`, `detect_signals`, and so on).
6. **What changed versus Run 2:** Market intelligence made 15 generations instead of 191. Cross-signal finished with 6 signals instead of 0. Competitor intelligence still hit the 16,384 completion ceiling once. Internal intelligence retrieved nothing because the scripted request carried no workspace.

---

## 2. End-to-End Workflow Metrics

### 2.1 Workflow Totals (Session `7943eddb-2234-4e0a-afc5-4cc15fe9f30e`)

- **Total Langfuse Observations:** 247 (194 chains, 45 LLM generations, 8 tool spans)
- **Total LLM Calls:** 45 generations across 6 components
- **Total Input Tokens:** 90,867 tokens
- **Total Output (Completion) Tokens:** 184,291 tokens, of which 146,846 are reasoning tokens
- **Total Tokens Consumed:** **275,158 tokens**
- **Cumulative LLM Latency:** 1,876.29 s (~31.3 min)
- **Wall-Clock Duration:** 27 min 26 s (`2026-11-29 17:10:41` $\to$ `17:38:08` UTC). Traced observations run `17:11:26` $\to$ `17:38:04` UTC.
- **Total Tool Calls:** 8 calls (26.76 s total latency)
- **Total Findings Produced:** **35 findings**
- **Total Sources / Evidence Produced:** **32 evidence records**
- **Final Run Status:** `completed`

---

## 3. Granular Breakdown by Agent

| Agent / Worker | Calls | Input Tokens | Output Tokens | Total Tokens | % of Total | Total Latency (s) | Avg Latency / Call | Findings | Outcome Status |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`competitor_intelligence`** | 20 | 34,508 | 56,399 | **90,907** | 33.0% | 653.32 s (~10.9 min) | 32.67 s | 17 | `partial` |
| **`cross_signal`** | 3 | 20,073 | 49,193 | **69,266** | 25.2% | 568.05 s (~9.5 min) | **189.35 s** | 6 signals | `completed` |
| **`market_intelligence`** | 15 | 18,185 | 43,559 | **61,744** | 22.4% | 365.74 s (~6.1 min) | 24.38 s | 18 | `completed` |
| **`decision_analysis`** | 2 | 15,743 | 29,449 | **45,192** | 16.4% | 237.25 s (~4.0 min) | 118.62 s | 6 questions | `completed` |
| **`orchestrator`** | 4 | 1,944 | 3,770 | **5,714** | 2.1% | 35.26 s (~0.6 min) | 8.82 s | Plan (3 tasks) | `completed` |
| **`internal_intelligence`** | 1 | 414 | 1,921 | **2,335** | 0.8% | 16.68 s (~0.3 min) | 16.68 s | 0 | `no_evidence` |
| **Grand Total** | **45** | **90,867** | **184,291** | **275,158** | **100%** | **1,876.29 s** | **41.70 s** | **35** | — |

Output tokens include reasoning tokens. Reasoning by agent: competitor 44,639, market 39,347, cross-signal 39,811, decision analysis 18,385, orchestrator 3,066, internal 1,598.

Customer trends was not in the plan. The planner assigned competitor, market, and internal only.

---

## 4. Tool Invocations Summary

| Tool Name | Invocations | Total Latency (s) | Avg Latency / Call | Description |
| :--- | :---: | :---: | :---: | :--- |
| **`tool_serper`** | 5 | 15.48 s | 3.10 s | Google search snippets via Serper for market and competitor queries |
| **`tool_newsapi`** | 2 | 6.47 s | 3.24 s | News search during competitor research |
| **`tool_web_search`** | 1 | 4.81 s | 4.81 s | Web search for the export-control market task |
| **Total Tools** | **8** | **26.76 s** | **3.34 s** | Tool spans recorded on this Langfuse session |

Page scrapes are logged in the worker console and are not separate Langfuse tool spans.

---

## 5. Deep-Dive Agent Profiling

### 5.1 Market Intelligence: 15 Calls, Run Completed (61,744 Tokens)

- **Metrics:** 61,744 tokens (18,185 in, 43,559 out, 39,347 reasoning), 15 calls, 365.74 s, 18 findings, 15 evidence records. Status `completed`.
- **What the run did:** The planner produced six research tasks (market size, product comparison, technology trends, export controls, adoption news, pricing and total cost). Each task searched, scraped a short list of pages, judged the pages in one structured call, and analyzed the kept pages. The worker then concluded.
- **Versus Run 2:** Run 2 recorded 191 market generations and 513,413 tokens, because that build judged URLs and claims one at a time. This run's market worker is the batched page-verdict path, and Langfuse shows 15 generations for the same kind of NVIDIA competitive brief.

### 5.2 Competitor Intelligence: Largest Share of Tokens, One Truncated Call (90,907 Tokens)

- **Metrics:** 90,907 tokens (34,508 in, 56,399 out, 44,639 reasoning), 20 calls, 653.32 s, 17 findings, 17 evidence records. Status `partial`.
- **Why it is partial:** During `final_report`, the structured `CompetitorProfile` call failed once with `LengthFinishReasonError`: `completion_tokens=16384`, `reasoning_tokens=2234`, `prompt_tokens=2000`. The worker still emitted 17 grounded findings. The console recorded two claims as not grounded (a Google Cloud TPU/A3 claim and an Intel Xeon 6 / Gaudi 3 claim) because a number in the claim was not in the cited source.
- **Scope:** Six rivals were in the task: AMD, Google, Intel, AWS, Broadcom, and Cisco Systems.

### 5.3 Cross-Signal: 6 Signals, Reasoning-Heavy (69,266 Tokens)

- **Metrics:** 69,266 tokens (20,073 in, 49,193 out, 39,811 reasoning), 3 calls, 568.05 s. Status `completed`, 6 signals.
- **Signals:**
  1. Intel Xe architecture underpins the forthcoming Crescent Island inference GPU (dependency).
  2. NVIDIA networking leadership precedes expected open-standard switch silicon (timing).
  3. Open-standard switch silicon conditions NVIDIA's Ethernet switch leadership (dependency).
  4. Broadcom's custom AI silicon depends on networking integration and hyperscaler co-development (dependency).
  5. NVIDIA networking revenue growth outpaces data-center accelerator CAGR (momentum).
  6. Google AI Hypercomputer is the portfolio through which TPU infrastructure is deployed (dependency).
- **Versus Run 2:** Run 2's lenses 2 and 3 died on the 16,384 ceiling and the four remaining candidates were discarded, leaving 0 signals. This run's three lens calls all returned, and collect kept 6 signals. Reasoning still consumed most of the output (39,811 of 49,193).

### 5.4 Decision Analysis: Completed, Advisory Questions, Empty Recommendation List (45,192 Tokens)

- **Metrics:** 45,192 tokens (15,743 in, 29,449 out, 18,385 reasoning), 2 calls, 237.25 s. Status `completed`.
- **Stored result:** 3 opportunities, 4 risks, 7 priorities, 5 recommended actions, 3 options, 6 decision questions, 12 additional-information items. Metadata records those validated counts and `source_stage: cross_signal`.
- **Why the console said 0 recommendations:** `question_recommendations` is an empty list. The six decision questions carry the advisory text inside each question. The script counts `question_recommendations`, so it printed `completed (0 recommendation(s))` even though the analysis itself completed.

### 5.5 Internal Intelligence: Planner Only, No Evidence (2,335 Tokens)

- **Metrics:** 2,335 tokens, 1 call, 16.68 s, 0 findings. Status `no_evidence`.
- **Why:** The log line is `Internal retrieval skipped: the task carries no workspace_id.` The scripted `BusinessRequest` has a company name and competitor targets. It does not attach the mock SQLite database, the mock API at `http://127.0.0.1:8088`, or a handbook workspace. The worker planned one query and stopped.

### 5.6 Orchestrator: Plan and Gates (5,714 Tokens)

- **Metrics:** 5,714 tokens, 4 calls, 35.26 s. Plan id `c7c96657-39bc-4c3f-b533-bd1402c8c697`, 3 tasks.
- **Checkpoint 2:** Verification status was `verified` (35 findings assessed). The script set `extras.auto_review`, so the checkpoint continued into cross-signal instead of waiting for a person. Langfuse prompt fetches for `edrak-planner-prompt` and `edrak-internal-query-planner` with label `production` returned 404; both nodes used their built-in fallback prompts.

---

## 6. Root-Cause Analysis

### 6.1 Competitor Status `partial`

The only hard model failure in the log is the `CompetitorProfile` length cutoff in `final_report` (16,384 completion tokens). The worker did not fail the task. It returned 17 findings and was marked `partial`. Two later grounding checks rejected claims whose numbers were not in the cited pages.

### 6.2 Internal Status `no_evidence`

Retrieval is gated on `workspace_id`. This run was started from `scripts/run_pipeline.py` with `--company NVIDIA` and six `--target` values. That builder does not attach internal data sources, so the worker never opened `nvidia_enterprise.db` or the mock API.

### 6.3 Decision Console Count versus Stored Analysis

Decision analysis did run, and it completed from the 6 cross-signals. The empty count is the `question_recommendations` field. The recommendations that were produced live on `decision_questions` (6), `recommended_actions` (5), `options` (3), `risks` (4), and `opportunities` (3).

### 6.4 Checkpoint 2 Did Not Block the Brief

Verification passed with status `verified`. Auto-review continued to cross-signal, decision analysis, and finalize. The artifact status is `completed` and `error` is null.

---

## 7. Actionable Optimization Recommendations

| Problem Area | Root Cause | Proposed Solution | Expected Impact |
| :--- | :--- | :--- | :--- |
| **Competitor `CompetitorProfile` cutoff** | One structured call spent the 16,384 completion budget (`LengthFinishReasonError`, prompt only 2,000 tokens). | Split the profile into one call per rival, or cap reasoning and ask for a shorter schema. | Removes the truncation that left the worker `partial`. |
| **Cross-signal reasoning cost** | 3 lens calls emitted 39,811 reasoning tokens, 81% of that stage's output, at 189 s average. | Ask the lens prompt for a short rationale and a bounded signal list before free reasoning. | Cuts the 568 s cross-signal stage without dropping the 6 signals this run already produced. |
| **Internal `no_evidence`** | Scripted requests have no `workspace_id`, so retrieval returns before any database or API call. | Pass the NVIDIA mock database, mock API, and handbook workspace on the request when a full internal comparison is required. | Restores the internal findings Run 2 produced from `nvidia_enterprise.db` and `127.0.0.1:8088`. |
| **Decision summary shows 0 recommendations** | The console counts `question_recommendations`, and that list is empty while `decision_questions` holds the advisory text. | Write the per-question recommendation into `question_recommendations`, or count `decision_questions` in the summary. | The brief summary matches the 6 recommendations already stored on the analysis. |
