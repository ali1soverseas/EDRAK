/** Shapes returned by /api/usage (backend/src/edrak/usage/schemas.py). */

export type UsageRange = "24h" | "7d" | "30d" | "90d";
export type ConnectionState = "connected" | "not_configured" | "unreachable" | "auth_failed" | "error" | "not_found" | "demo";

export interface UsageConnection {
  state: ConnectionState;
  host: string | null;
  project_name: string | null;
  detail: string;
  demo: boolean;
  langfuse_url: string | null;
}

export interface Kpi {
  value: number | null;
  previous: number | null;
  delta_pct: number | null;
  estimated: boolean;
}

export interface UsageKpis {
  spend: Kpi;
  runs: Kpi;
  cost_per_run: Kpi;
  tokens: Kpi;
  llm_calls: Kpi;
  avg_duration_ms: Kpi;
  success_rate: Kpi;
  avg_quality: Kpi;
  error_rate: Kpi;
  p95_latency_ms: Kpi;
}

export interface SeriesPoint {
  t: string;
  cost: number | null;
  tokens: number | null;
  calls: number | null;
  errors: number | null;
  runs: number;
}

export interface BreakdownRow {
  key: string;
  cost: number | null;
  cost_estimated: boolean;
  tokens_in: number;
  tokens_out: number;
  calls: number;
  errors: number;
  p50_ms: number | null;
  p95_ms: number | null;
  share: number | null;
}

export interface Insight {
  id: string;
  tone: "positive" | "neutral" | "warning";
  params: Record<string, unknown>;
}

export interface QualityPoint {
  request_id: string;
  title: string;
  quality: number;
  cost: number | null;
  started_at: string | null;
}

export interface UsageOverview {
  connection: UsageConnection;
  range: UsageRange;
  start: string;
  end: string;
  bucket: "hour" | "day";
  kpis: UsageKpis;
  series: SeriesPoint[];
  insights: Insight[];
  breakdown: Record<"agent" | "model" | "feature" | "prompt", BreakdownRow[]>;
  quality: { metrics: Record<string, number>; points: QualityPoint[]; series: { t: string; quality: number }[] };
  cost_coverage: { langfuse: number; estimated: number; unknown: number; unpriced_models: string[] };
  truncated: boolean;
}

export interface UsageRunRow {
  request_id: string;
  title: string;
  use_case: string | null;
  launched_by: string | null;
  status: string;
  stage: string | null;
  started_at: string | null;
  duration_ms: number | null;
  cost: number | null;
  cost_estimated: boolean;
  tokens: number | null;
  llm_calls: number | null;
  errors: number | null;
  agents: string[];
  quality: number | null;
  brief_id: string | null;
}

export interface UsageRuns {
  connection: UsageConnection;
  rows: UsageRunRow[];
  total: number;
  page: number;
  page_size: number;
}

export interface RunGeneration {
  id: string;
  trace_id: string | null;
  name: string;
  agent: string;
  step: string | null;
  model: string;
  prompt: string | null;
  start_ms: number | null;
  latency_ms: number | null;
  ttft_ms: number | null;
  input_tokens: number;
  output_tokens: number;
  cost: number | null;
  cost_source: "langfuse" | "estimated" | "unknown";
  error: boolean;
  status_message: string | null;
  input_preview: string | null;
  output_preview: string | null;
}

export interface Lane {
  agent: string;
  calls: number;
  cost: number | null;
  first_ms: number;
  last_ms: number;
  segments: { id: string; start_ms: number; end_ms: number; error: boolean }[];
}

export interface UsageRunDetail {
  connection: UsageConnection;
  run: UsageRunRow;
  source_count: number;
  workers: Record<string, string>;
  agents: BreakdownRow[];
  lanes: Lane[];
  steps: { name: string; start_ms: number; end_ms: number }[];
  span_ms: number;
  generations: RunGeneration[];
  scores: { name: string; value: number; source: "edrak" | "langfuse"; comment: string | null }[];
  traces: { id: string; name: string; started_at: string | null; url: string | null }[];
  langfuse_url: string | null;
  resumed: boolean;
}
