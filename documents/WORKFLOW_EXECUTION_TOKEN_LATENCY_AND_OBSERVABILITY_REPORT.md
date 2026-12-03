# EDRAK Workflow Execution, Token Usage, Latency & Observability Report

**Document Version:** 1.0.0  
**Environment:** Production / Local Staging (`EDRAK 2.0.0`)  
**Analyzed Run Session ID:** `484dcc8cdd5e8878d83dc348aa7b6dfa`  
**Prior Run Session ID:** `f5e3051aaec5421ed6bd7fdad9321d10`  
**Configured LLM Model:** `nvidia/nemotron-3.5-super-vl-120b-a12b` via NVIDIA NIM API (`https://integrate.api.nvidia.com/v1`)  

---

## 1. Executive Summary

This technical report provides a comprehensive post-run analysis of the end-to-end EDRAK competitive intelligence workflow. It covers:
1. **Token Consumption & Cost Drivers:** Input, completion, and internal model reasoning tokens per agent and for the complete multi-agent pipeline.
2. **Latency & Execution Profiles:** Identification of execution bottlenecks and time spent in retrieval, reasoning, and synthesis.
3. **Failure Analysis & Error Diagnosis:** Root-cause explanation of why `customer_trends` consumed 143k tokens but saved 0 findings due to a 300-second watchdog cancellation.
4. **Langfuse Trace Tagging Architecture:** The resolution for propagating agent identities and trace tags into the Langfuse UI filter bar.
5. **Concrete Optimization Strategies:** Recommended controls to reduce token burn by up to 50% and eliminate agent timeouts.

---

## 2. End-to-End Workflow Metrics

### 2.1 Workflow Totals (Session `484dcc8cdd5e8878d83dc348aa7b6dfa`)

- **Total LLM Calls:** 95 generations across 6 agents
- **Total Input Tokens:** 217,718 tokens
- **Total Output (Completion) Tokens:** 40,303 tokens
- **Total Internal Reasoning Tokens (`output_reasoning`):** 198,659 tokens
- **Total Tokens Consumed:** **491,368 tokens**
- **Wall-Clock Duration:** ~27 minutes (`2026-11-22 03:56:11` $\to$ `04:23:51` UTC)
- **Total Findings Produced:** **46 verified findings**

---

## 3. Granular Breakdown by Agent

| Agent / Worker | Calls | Input Tokens | Output Tokens | Reasoning Tokens | Total Tokens | % of Total | Wall-Clock Time | Findings | Outcome Status |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`competitor_intelligence`** | 15 | 75,958 | 10,826 | 63,204 | **149,988** | 30.5% | 909 s (~15.1 min) | 18 | `partial` |
| **`customer_trends`** | 18 | 64,999 | 11,796 | 31,946 | **143,429** | 29.2% | 293 s (~4.9 min) | 0 | `partial` *(Timeout)* |
| **`market_intelligence`** | 43 | 20,129 | 6,096 | 54,555 | **80,780** | 16.4% | 578 s (~9.6 min) | 18 | `partial` |
| **`cross_signal`** | 3 | 29,268 | 7,391 | 20,648 | **57,307** | 11.7% | 230 s (~3.8 min) | Matrix | `completed` |
| **`orchestrator`** | 11 | 18,217 | 244 | 12,050 | **30,511** | 6.2% | 68 s (~1.1 min) | Plan | `completed` |
| **`internal_intelligence`** | 5 | 9,147 | 3,950 | 16,256 | **29,353** | 6.0% | 136 s (~2.3 min) | 10 | `completed` |
| **Grand Total** | **95** | **217,718** | **40,303** | **198,659** | **491,368** | **100%** | **~27 min** | **46** | — |

---

## 4. Deep-Dive Agent Profiling & Bottlenecks

### 4.1 NVIDIA Nemotron Reasoning Overhead
- The configured model `nvidia/nemotron-3.5-super-vl-120b-a12b` generates deep internal chain-of-thought before emitting structured JSON.
- **Reasoning tokens accounted for 198,659 tokens (40.4% of all consumed tokens).**
- This explains why visible completion tokens were only 40,303 while the total token count billed and logged in Langfuse reached nearly 500,000 tokens.

---

### 4.2 Competitor Intelligence: High Token Volume & Longest Duration
- **Metrics:** 149,988 tokens (75.9k in, 10.8k out, 63.2k reasoning), 909 seconds (15.1 minutes).
- **Why so heavy:**
  1. The business request targeted **6 enterprise competitors**: Advanced Micro Devices (AMD), Google, Intel, AWS, Broadcom, and Cisco Systems.
  2. The research plan contained **29 discrete requirements** (chip architecture, memory bandwidth, thermal TDP, liquid cooling, Ethernet vs InfiniBand, ASP pricing, software moats).
  3. The agent evaluated requirements individually, injecting prior run findings and retrieved web passages into each prompt context.
  4. Each 120B call averaged ~4,200 reasoning tokens and 55–65 seconds, leading to a cumulative 15-minute runtime.

---

### 4.3 Customer Trends: The 143k Token Zero-Finding Failure Mode
- **Metrics:** 143,429 tokens across 18 calls, 0 findings saved, status: `partial`.
- **Diagnostic Timeline:**
  1. `04:03:04 UTC`: Worker dispatched and retrieved 278 raw social comments and posts across YouTube and Apify.
  2. `04:03:15` $\to$ `04:07:57 UTC`: The worker initiated LLM batch analysis across 18 chunks to extract sentiment, complaints, and purchasing trends.
  3. `04:07:57 UTC`: The worker hit its hard internal execution limit of **300 seconds (5 minutes)**:
     ```
     [run_events] "the run stopped at its time limit of 300 s"
     [run_events] "Step analyze stopped with CancelledError"
     [run_events] "Finished: 0 findings from 278 sources"
     ```
  4. **Conclusion:** All 143,429 tokens were spent performing LLM inferences, but the task was cancelled right before writing the findings to SQLite.

---

### 4.4 Market Intelligence: High Call Count (43 Calls)
- **Metrics:** 80,780 tokens, 43 calls, 578 seconds (9.6 minutes), 18 findings.
- **Why so many calls:**
  - Market Intelligence uses an iterative evaluation loop (`source_is_relevant` and `Usefulness`) that invokes the LLM after every single web search query to assess relevance and extract title rankings.
  - While individual prompts were compact (~460 input tokens), performing 43 calls on a 120B reasoning model resulted in 54.5k reasoning tokens.

---

### 4.5 Cross-Signal: Context Concentration
- **Metrics:** 57,307 tokens across only 3 calls (averaging ~9,700 input tokens per call).
- **Role:** Aggregates all findings, limitations, and evidence items from all 4 upstream workers into a single synthesis prompt to uncover systemic market contradictions.

---

### 4.6 Internal Intelligence: High Efficiency
- **Metrics:** 29,353 tokens, 5 calls, 136 seconds, 10 verified findings.
- **Why efficient:**
  - Queries local ChromaDB vector store, local Mock SQLite database (`nvidia_enterprise.db`), local Mock REST API (`http://127.0.0.1:8088`), and Neo4j GraphRAG.
  - Generates zero web search calls, zero rate-limit retries, and high evidence density per chunk.

---

## 5. Langfuse Observability & Trace Tagging Fix

### 5.1 The Root Cause of Untagged Traces
1. **Langfuse v2/v3 SDK Behavior:** The `CallbackHandler` constructor only accepts `public_key` and does not accept `tags` or `trace_name`. Instead, `_parse_langfuse_trace_attributes()` extracts trace attributes from the LangChain model's **`metadata`** and **`tags`** dictionaries.
2. **Missing Inheritance:** `get_chat_model()` previously instantiated `ChatOpenAI` without passing `tags` or `metadata`, causing every trace to appear as an untagged, generic `ChatOpenAI` generation in the Langfuse UI.

### 5.2 The Implementation Fix
1. **Ambient Context Tracking ([`backend/src/edrak/core/observability.py`](file:///d:/Courses/NTI%20-%20Agentic%20AI/Technical/Final%20project/Final/EDRAK/backend/src/edrak/core/observability.py)):**
   Added thread-safe `contextvars` to maintain active agent identity and session IDs across asynchronous worker tasks:
   ```python
   _CURRENT_AGENT: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("_CURRENT_AGENT", default=None)
   _CURRENT_SESSION_ID: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("_CURRENT_SESSION_ID", default=None)
   ```
2. **Model Construction & Propagation ([`backend/src/edrak/core/llm.py`](file:///d:/Courses/NTI%20-%20Agentic%20AI/Technical/Final%20project/Final/EDRAK/backend/src/edrak/core/llm.py)):**
   Configured `get_chat_model()`, `get_structured()`, and `get_json_object()` to set:
   ```python
   extra_kwargs["tags"] = [f"agent:{effective_agent}"]
   extra_kwargs["metadata"] = {
       "agent": effective_agent,
       "langfuse_tags": [f"agent:{effective_agent}"],
       "langfuse_trace_name": f"agent-{effective_agent}",
       "langfuse_session_id": str(sid),
   }
   ```
3. **Trace-Level Tags for UI Filtering ([`backend/src/edrak/api/run_manager.py`](file:///d:/Courses/NTI%20-%20Agentic%20AI/Technical/Final%20project/Final/EDRAK/backend/src/edrak/api/run_manager.py)):**
   Updated `RunManager._graph_config` to inject all participating agent tags into the root trace:
   ```python
   agent_tags = [f"agent:{w}" for w in (worker_types or [])]
   tags = list(dict.fromkeys(base_tags + agent_tags + ["agent:orchestrator", "agent:cross_signal", "agent:verification"]))
   ```
   **Result:** The Langfuse UI **Traces** table now populates the **Tags** column with `agent:<worker_name>` so traces can be filtered by agent directly.

---

## 6. Actionable Optimization Recommendations

| Problem Area | Root Cause | Proposed Solution | Expected Impact |
| :--- | :--- | :--- | :--- |
| **`customer_trends` 0 Findings** | Hard 300 s watchdog timeout during batch analysis of 278 items. | 1. Cap raw source analysis to 50 top items.<br>2. Increase worker timeout to 600 s. | Prevents waste of 143k tokens; guarantees saved findings. |
| **Excessive Reasoning Tokens** | 120B reasoning model generates ~4k hidden tokens per yes/no or title ranking check. | Set `max_tokens: 1024` for classification and extraction nodes in `market_intelligence`. | Reduces overall workflow tokens by ~80,000 tokens (16%). |
| **`competitor_intelligence` Latency** | Iterating over 29 individual requirements sequentially across 6 competitors. | Group the 29 requirements into 4 thematic batches (Hardware Specs, Networking, Pricing/TCO, Software). | Reduces round-trips from 15 to 4; saves ~7 minutes wall-clock time. |
| **Provider Exhaustion** | Search APIs (Serper, Tavily) running out of credits mid-workflow. | Maintain automated fallback to DuckDuckGo / SearXNG or mock endpoints when API returns HTTP 400/432. | Eliminates search gaps and empty worker results. |
