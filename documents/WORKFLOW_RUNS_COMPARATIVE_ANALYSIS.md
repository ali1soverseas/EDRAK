# EDRAK Multi-Agent Workflow: Comparative Run Analysis Report

**Document Version:** 1.0.0  
**Repository:** `EDRAK 2.0.0`  
**Compared Sessions:**
- **Run 1 (Baseline Report):** [`WORKFLOW_EXECUTION_TOKEN_LATENCY_AND_OBSERVABILITY_REPORT.md`](file:///d:/Courses/NTI%20-%20Agentic%20AI/Technical/Final%20project/Final/EDRAK/docs/WORKFLOW_EXECUTION_TOKEN_LATENCY_AND_OBSERVABILITY_REPORT.md) (Session `484dcc8cdd5e8878d83dc348aa7b6dfa`, `2026-11-22 04:02:59` UTC)
- **Run 2 (Latest Report):** [`WORKFLOW_EXECUTION_TOKEN_LATENCY_AND_OBSERVABILITY_REPORT_RUN_2.md`](file:///d:/Courses/NTI%20-%20Agentic%20AI/Technical/Final%20project/Final/EDRAK/docs/WORKFLOW_EXECUTION_TOKEN_LATENCY_AND_OBSERVABILITY_REPORT_RUN_2.md) (Session `4ba35a5a1724f49105226426d68cb9da`, `2026-11-24 04:08:43` UTC)  
**Configured LLM:** `nvidia/nemotron-3.5-super-vl-120b-a12b` via NVIDIA NIM  

---

## 1. Executive Comparison & Key Takeaways

| Dimension | Run 1 (`484dcc8cdd5e...`) | Run 2 (`4ba35a5a1724...`) | Variance / Impact |
| :--- | :--- | :--- | :--- |
| **Total Findings Produced** | 46 findings | **122 findings** | **+165%** ($\times 2.65$ finding yield) |
| **Total Token Consumption** | 491,368 tokens | **948,880 tokens** | **+93.1%** (~2x token consumption) |
| **Total LLM Calls** | 95 calls | **229 calls** | **+141%** (Driven by Market agent expansion) |
| **Total Wall-Clock Latency** | ~27 minutes | **~88 minutes** | **+225%** (Extended research depth) |
| **Cross-Signal Report** | Produced (Matrix) | **Empty (`signals: []`)** | Regression: 16k token limit crash & validation filter |
| **Strategic Decisions** | Options & Actions Generated | **None (`decisions: []`)** | Regression: Gated on empty cross-signals |
| **Customer Trends Worker** | Dispatched (Timed out at 300s) | Skipped in plan | Eliminated 143k token waste from timeout |

---

## 2. End-to-End Workflow Totals Comparison

The following table compares high-level execution parameters across the entire multi-agent pipeline:

| Metric | Run 1 (`484dcc8c...`) | Run 2 (`4ba35a5a...`) | Absolute Difference | Relative Change |
| :--- | :---: | :---: | :---: | :---: |
| **LLM Generations (Calls)** | 95 | 229 | +134 calls | **+141.1%** |
| **Input Tokens** | 217,718 | 368,490 | +150,772 tokens | **+69.2%** |
| **Output / Completion Tokens** | 40,303 | 580,390 | +540,087 tokens | **+1339.8%** |
| **Internal Reasoning Tokens** | 198,659 | Included in output | — | Model CoT included |
| **Total Tokens Billed** | **491,368** | **948,880** | **+457,512 tokens** | **+93.1%** |
| **Verified Findings Stored** | 46 | **122** | **+76 findings** | **+165.2%** |
| **Retrieved Evidence Sources** | ~60 | **134** | +74 sources | **+123.3%** |
| **Tool / Search Calls** | 38 | **136** | +98 calls | **+257.9%** |
| **Cumulative LLM Duration** | ~2,100 s (~35 min) | **5,462.6 s (~91 min)** | +3,362.6 s | **+160.1%** |
| **Workflow Final Status** | `partial` | `completed` | Status upgraded | Resolved DB locks |

---

## 3. Agent-by-Agent Granular Comparison

### 3.1 LLM Calls & Token Consumption

| Agent / Component | Run 1 Calls | Run 2 Calls | Run 1 Tokens | Run 2 Tokens | Token Change | Run 1 % Share | Run 2 % Share |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **`market_intelligence`** | 43 | **191** | 80,780 | **513,413** | **+432,633 (+535%)** | 16.4% | **54.1%** |
| **`competitor_intelligence`**| 15 | **25** | 149,988 | **345,173** | **+195,185 (+130%)** | 30.5% | **36.4%** |
| **`cross_signal`** | 3 | 3 | 57,307 | **36,988** | **-20,319 (-35%)** | 11.7% | **3.9%** |
| **`internal_intelligence`** | 5 | 4 | 29,353 | **30,130** | **+777 (+2.6%)** | 6.0% | **3.2%** |
| **`orchestrator`** | 11 | 6 | 30,511 | **23,176** | **-7,335 (-24%)** | 6.2% | **2.4%** |
| **`customer_trends`** | 18 | 0 | 143,429 | 0 | **-143,429 (-100%)** | 29.2% | **0.0%** |
| **Total** | **95** | **229** | **491,368** | **948,880** | **+457,512 (+93.1%)** | **100%** | **100%** |

---

### 3.2 Findings & Output Quality

| Agent / Component | Run 1 Findings | Run 2 Findings | Variance | Run 1 Status | Run 2 Status | Notes |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **`competitor_intelligence`**| 18 | **78** | **+60 (+333%)** | `partial` | `partial` | Massive coverage increase across AMD, Google, Intel, AWS, Broadcom, Cisco |
| **`market_intelligence`** | 18 | **44** | **+26 (+144%)** | `partial` | `partial` | Deeper extraction across US & global cloud hyperscaler demand |
| **`internal_intelligence`** | 10 | **12** | **+2 (+20%)** | `completed` | `completed` | Introspected mock relational DB (`nvidia_enterprise.db`) & REST API cleanly |
| **`customer_trends`** | 0 | — | 0 | `partial` (timeout) | Skipped | Avoided burning 143k tokens with 0 findings |
| **`cross_signal`** | Matrix | **0 signals** | **-100%** | `completed` | `completed` | Lenses 2 & 3 crashed on 16k reasoning ceiling; 4 candidates rejected |
| **Total Verified Findings** | **46** | **122** | **+76 (+165%)** | — | — | **Highest verified factual density recorded in EDRAK** |

---

## 4. Deep-Dive Comparison: What Changed and Why

### 4.1 Major Improvements in Run 2
1. **Finding Production Soared ($46 \to 122$ findings):**
   - Competitor Intelligence produced **78 high-confidence findings** (versus 18 in Run 1) covering memory bandwidth, Blackwell B200 packaging, InfiniBand vs Spectrum-X, and liquid cooling across 6 rivals.
   - Market Intelligence doubled verified market signals ($18 \to 44$).
2. **Internal Intelligence Concurrency Fix Verified:**
   - Run 2 executed all text-to-SQL queries and REST microservice calls against `nvidia_enterprise.db` with zero `database is locked` errors following the SQLite WAL mode and busy timeout upgrade.
3. **No Unproductive Timeouts:**
   - In Run 1, Customer Trends burned 143k tokens and crashed at 300 seconds without saving anything. In Run 2, this wasted expenditure was completely eliminated.

### 4.2 Major Regressions in Run 2
1. **The Cross-Signal Breakdown ($1 \to 0$ reports):**
   - **Run 1:** Fed a smaller set of 46 findings into Cross-Signal; the model stayed within token limits and successfully synthesized cross-worker themes.
   - **Run 2:** Fed **118 findings** into the prompt. The 120B model generated over 15,000 internal reasoning tokens per call, blowing past the 16,384 token ceiling on Lenses 2 & 3 (`LengthFinishReasonError`).
   - The 4 candidates produced by Lens 1 were discarded during multi-domain validation because they only cited findings from a single worker.
2. **Absence of Strategic Decisions ($1 \to 0$ decisions):**
   - Because Cross-Signal output was empty, Decision Analysis concluded `"insufficient_evidence"` and generated 0 strategic options or prioritized recommendations.
   - Run 1 generated actionable options; Run 2 generated an empty decisions list.
3. **Market Intelligence Token Inflation (513k Tokens):**
   - Market Intelligence jumped from 43 calls to **191 calls** because it evaluated candidate URLs and extracted claims in single-item loops rather than batching.

---

## 5. Strategic Roadmap & Recommended Actions

| Area | Current Behavior (Run 2) | Target Behavior (Next Run) | Action Required |
| :--- | :--- | :--- | :--- |
| **Cross-Signal Input Context** | 118 raw findings causing 16k reasoning blowout | Top 30-40 clustered findings | Add pre-ranking filter before calling Cross-Signal lenses. |
| **Cross-Worker Corroboration** | Candidate signals cite only 1 worker | Convergence requires $\ge 2$ worker domains | Update Cross-Signal prompt with strict instruction: *"Every convergence signal MUST cite $\ge 1$ finding from Competitor AND $\ge 1$ from Market/Internal"*. |
| **Market Agent Batching** | 191 single-item LLM invocations | ~25 batched invocations | Batch claims into unified extraction requests (5 claims per prompt). Saves ~300k output tokens. |
| **Decision Analysis Fallback** | Generates 0 decisions if signals are empty | Generate baseline decisions from worker findings directly | Allow Decision Analysis to synthesize options from top worker findings if Cross-Signal produces 0 signals. |
