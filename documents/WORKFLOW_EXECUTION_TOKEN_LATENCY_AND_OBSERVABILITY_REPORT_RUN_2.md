# EDRAK Workflow Execution, Token Usage, Latency & Observability Report (Run 2)

**Document Version:** 1.0.0  
**Environment:** Production / Local Staging (`EDRAK 2.0.0`)  
**Analyzed Run Session ID:** `4ba35a5a1724f49105226426d68cb9da`  
**Prior Run Session ID:** `484dcc8cdd5e8878d83dc348aa7b6dfa`  
**Execution Timestamp:** `2026-11-24 04:08:43` $\to$ `05:36:59` UTC  
**Configured LLM Model:** `nvidia/nemotron-3.5-super-vl-120b-a12b` via NVIDIA NIM API (`https://integrate.api.nvidia.com/v1`)  

---

## 1. Executive Summary

This technical report provides a comprehensive post-run analysis of the EDRAK competitive intelligence workflow execution for run **`4ba35a5a1724f49105226426d68cb9da`**. It covers:
1. **Token Consumption & Volume:** Total tokens (948,880), input tokens (368,490), and output/completion tokens (580,390) measured in Langfuse.
2. **Latency & Execution Profiles:** Cumulative LLM latency of ~91.0 minutes (5,462.63 seconds) across 229 LLM calls.
3. **Tool Invocations:** 136 search operations across `tool_serper` and `tool_web_search`.
4. **Failure Analysis for Cross-Signal & Decisions:**
   - Why Cross-Signal produced **0 final signals** (2 out of 3 lenses suffered `LengthFinishReasonError` due to Nemotron's 16K reasoning token limit; remaining 4 candidates were rejected for lack of multi-worker corroboration).
   - Why there are **no decisions** (`decisions: None` and 0 rows in the `decisions` table): Decision Analysis entered `"insufficient_evidence"` because the cross-signal input was empty, and Checkpoint 2 (Human Review) was auto-completed because verification passed with 0 contradictions.
5. **Observability Verification:** Confirmation that Langfuse trace metadata and agent tags (`agent:<worker>`) correctly attribute calls to their respective agents.
6. **Actionable Optimizations:** Targeted fixes for Market agent claim batching and Cross-Signal context truncation.

---

## 2. End-to-End Workflow Metrics

### 2.1 Workflow Totals (Session `4ba35a5a1724f49105226426d68cb9da`)

- **Total Langfuse Observations:** 965 (600 Chains, 229 LLM Generations, 136 Tool Spans)
- **Total LLM Calls:** 229 generations across 5 components
- **Total Input Tokens:** 368,490 tokens
- **Total Output (Completion) Tokens:** 580,390 tokens
- **Total Tokens Consumed:** **948,880 tokens**
- **Cumulative LLM Latency:** 5,462.63 s (~91.0 min)
- **Wall-Clock Duration:** ~88 minutes (`2026-11-24 04:08:43` $\to$ `05:36:59` UTC)
- **Total Tool Calls:** 136 calls (407.85 s total latency)
- **Total Findings Produced:** **122 verified findings**
- **Total Sources / Evidence Produced:** **134 evidence records**
- **Final Run Status:** `completed` / `done`

---

## 3. Granular Breakdown by Agent

| Agent / Worker | Calls | Input Tokens | Output Tokens | Total Tokens | % of Total | Total Latency (s) | Avg Latency / Call | Findings | Outcome Status |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`market_intelligence`** | 191 | 94,765 | 418,648 | **513,413** | 54.1% | 3,799.95 s (~63.3 min) | 19.90 s | 44 | `partial` |
| **`competitor_intelligence`** | 25 | 222,946 | 122,227 | **345,173** | 36.4% | 1,052.39 s (~17.5 min) | 42.10 s | 78 | `partial` |
| **`cross_signal`** | 3 | 25,490 | 11,498 | **36,988** | 3.9% | 358.15 s (~6.0 min) | **119.38 s** | 0 signals | `completed` *(0 signals)* |
| **`internal_intelligence`** | 4 | 9,431 | 20,699 | **30,130** | 3.2% | 178.30 s (~3.0 min) | 44.57 s | 12 | `completed` |
| **`orchestrator`** | 6 | 15,858 | 7,318 | **23,176** | 2.4% | 73.85 s (~1.2 min) | 12.31 s | Plan | `completed` |
| **Grand Total** | **229** | **368,490** | **580,390** | **948,880** | **100%** | **5,462.63 s** | **23.85 s** | **122** | — |

---

## 4. Tool Invocations Summary

| Tool Name | Invocations | Total Latency (s) | Avg Latency / Call | Description |
| :--- | :---: | :---: | :---: | :--- |
| **`tool_serper`** | 84 | 139.88 s | 1.67 s | Google search snippets via Serper API for competitor & market queries |
| **`tool_web_search`** | 52 | 267.97 s | 5.15 s | OpenSERP / Tavily web search scraper |
| **Total Tools** | **136** | **407.85 s** | **3.00 s** | All 136 search operations completed with zero unhandled exceptions |

---

## 5. Deep-Dive Agent Profiling & Root-Cause Diagnosis

### 5.1 Market Intelligence: High Call Count & Output Token Dominance (513k Tokens)
- **Metrics:** 513,413 tokens (94.7k in, 418.6k out), 191 calls, 3,800 seconds (63.3 minutes).
- **Why so heavy:**
  1. The agent iterated across all planned search queries and candidate URLs one by one.
  2. For every URL candidate, it performed multiple discrete LLM evaluations: `source_is_relevant`, `Usefulness`, `extract_claims`, and `claim_confidence`.
  3. With 191 individual calls on a 120B reasoning model, hidden internal chain-of-thought and structured JSON emitted **418,648 output tokens** (72.1% of all output tokens in the run).

### 5.2 Competitor Intelligence: High Input Context (222k Tokens)
- **Metrics:** 345,173 tokens (222.9k in, 122.2k out), 25 calls, 1,052 seconds (17.5 minutes), 78 findings.
- **Why so heavy:**
  1. Competitor Intelligence evaluated 6 enterprise rivals (AMD, Google, Intel, AWS, Broadcom, Cisco Systems).
  2. The prompt injected full competitor profiles, product specs, and retrieved web passages into each call, averaging **8,917 input tokens per call**.
  3. It produced the highest volume of verified findings (78 out of 122 findings in the run).

### 5.3 Internal Intelligence: Lean & Fast (30k Tokens)
- **Metrics:** 30,130 tokens, 4 calls, 178 seconds, 12 verified findings.
- **Why efficient:**
  - Queries local Mock SQLite database (`nvidia_enterprise.db` via SQLAlchemy introspector), local Mock REST API (`http://127.0.0.1:8088`), and ChromaDB handbook chunks.
  - Required only 4 calls for complete query planning, SQL synthesis, and result formatting.

---

## 6. Root-Cause Analysis: Why There is No Cross-Signal Report & No Decisions

### 6.1 The Cross-Signal Failure: 0 Final Signals
In `artifacts/runs/4ba35a5a1724f49105226426d68cb9da/cross_signal_tracing.json`:
1. **Lenses 2 & 3 Crashed with `LengthFinishReasonError`:**
   - Cross-Signal fed all 118 verified findings into Nemotron across 3 analytical lenses:
     - `strategic_alignment` (Lens 1): Succeeded and emitted 4 candidates.
     - `dependencies_and_evidence_gaps` (Lens 2): **Crashed** with:
       ```
       Could not parse response content as the length limit was reached -
       completion_tokens=16384, reasoning_tokens=15768, prompt_tokens=25503, error_type=LengthFinishReasonError
       ```
     - `timing_and_momentum` (Lens 3): **Crashed** with:
       ```
       Could not parse response content as the length limit was reached -
       completion_tokens=16384, reasoning_tokens=16384, prompt_tokens=25498, error_type=LengthFinishReasonError
       ```
   - The model's internal reasoning tokens completely consumed the 16,384 ceiling, cutting off the JSON before completion.
2. **All 4 Candidates from Lens 1 Discarded (`discarded_insufficient_support: 4`):**
   - In `collect_signals` ([CrossSignal/nodes.py](file:///d:/Courses/NTI - Agentic AI/Technical/Final project/Final/EDRAK/backend/src/edrak/CrossSignal/nodes.py#L1977-L1994)), signals classified as `CONVERGENCE` must be corroborated by findings from **at least 2 independent worker domains** (e.g. both Competitor and Market).
   - All 4 candidates cited findings originating from only 1 worker or named entities that lacked exact mention in the cited quotes, causing them to be discarded.
   - Result: `final_signal_count: 0`, leaving the signals array completely empty.

### 6.2 The Decision Analysis Failure: 0 Decisions
In `artifacts/evaluation_runs/4ba35a5a1724f49105226426d68cb9da/inputs/decision_analysis.json`:
1. **Direct Dependency on Cross-Signals:**
   - Decision Analysis is downstream of Cross-Signal. When it received 0 signals, it marked status as `"insufficient_evidence"`:
     > *"The Cross-Signal output for research run 4ba35a5a1724f49105226426d68cb9da contains no signals, signal IDs, or cross-signal relationships. No evidence-backed opportunities, risks, or prioritized actions can be identified ... because the supplied signal set is empty."*
   - It returned `options: []`, `opportunities: []`, `risks: []`, and `decisions: None`.
2. **Checkpoint 2 (Human Review) Bypassed:**
   - The verification gate detected 0 contradictory findings across the workers, which allowed the supervisor to automatically proceed to the final brief without holding at Checkpoint 2 for interactive decision entry.
   - Hence, `decisions` in the database table and the generated brief remained empty (`[]`).

---

## 7. Actionable Optimization Recommendations

| Problem Area | Root Cause | Proposed Solution | Expected Impact |
| :--- | :--- | :--- | :--- |
| **Market Agent 191 Calls & 418k Tokens** | Evaluating URLs and claims individually in 191 single-item loops. | Batch claims into unified extraction requests (5 claims per prompt). | Cuts LLM invocations from 191 to ~25; saves ~300,000 output tokens. |
| **Cross-Signal 16k Token Crash** | Prompting with 118 raw findings triggers 16,384 reasoning tokens and `LengthFinishReasonError`. | Pre-rank and truncate input to top 30-40 findings; instruct model to limit chain-of-thought. | Eliminates length cutoff; ensures Lenses 2 & 3 complete and return signals. |
| **Single-Worker Convergence Rejection** | LLM generates `CONVERGENCE` signals citing only 1 worker. | Prompt explicitly: *"Every convergence signal MUST cite $\ge 1$ finding from Competitor AND $\ge 1$ from Market/Internal"*. | Prevents all candidate signals from being discarded during validation. |
| **Competitor Agent 222k Input Tokens** | Large raw profiles and full web documents injected per requirement. | Apply extractive summarization on retrieved passages before injecting into battlecard prompts. | Saves ~100,000 input tokens per run. |
