/** Typed calls to the product endpoints beyond the MVP screens. Same cookie session as httpApi. */
import type { ActionPlanDoc, ActionPlanRow, BriefRevision, ChallengeResult } from "../types/brief3";
import type { UsageOverview, UsageRange, UsageRunDetail, UsageRuns } from "../types/usage";

import { langHeaders, uiLang } from "../lib/uiLang";

const BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "";

export class HttpError extends Error {
  constructor(readonly status: number, readonly detail: unknown) {
    super(typeof detail === "string" ? detail : (detail as { message?: string })?.message ?? `HTTP ${status}`);
  }
}

export async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const isForm = body instanceof FormData;
  const res = await fetch(`${BASE}/api${path}`, {
    method,
    credentials: "include",
    headers: langHeaders(body && !isForm ? { "Content-Type": "application/json" } : undefined),
    body: body === undefined ? undefined : isForm ? body : JSON.stringify(body),
  });
  if (!res.ok) {
    let detail: unknown = res.statusText;
    try {
      detail = (await res.json()).detail;
    } catch {
      /* not JSON */
    }
    throw new HttpError(res.status, detail);
  }
  return (res.status === 204 ? undefined : await res.json()) as T;
}

export const apiUrl = (path: string) => `${BASE}/api${path}`;

/* ---------------------------------------------------------------- company data sources (secrets never come back) */

interface SourceState { status: "untested" | "ok" | "error"; last_error: string | null; tested_at: string | null; updated_at: string; description: string | null; has_secret: boolean }
export interface DataSources {
  key_configured: boolean;
  demo_available: boolean;
  database: (SourceState & { db_id: string; display: string | null; allowed_tables: string[] | null }) | null;
  rest_api: (SourceState & { api_id: string; base_url: string; openapi_spec_url: string | null; header_names: string[]; has_inline_spec: boolean }) | null;
}
export interface SourceTest { ok: boolean; message: string; details: string[] }

/* ---------------------------------------------------------------- types */

export interface Link { platform: string; url: string; verified?: boolean; found_on_url?: string | null }
export interface Competitor {
  entity_id?: string; name: string; website?: string | null; website_domain?: string | null;
  discovered_by?: string; discovery_reason?: string | null; discovery_confidence?: number | null; links: Link[];
}
export interface Profile {
  name: string; aliases: string[]; industry: string | null; industries: string[]; industry_other: string | null; description: string;
  offerings: string[]; target_customers: string; target_customer_groups: string[]; goals: string[];
  markets: { entity_id?: string; name: string; relation: "serves" | "considers" }[];
  website: string; links: { id?: string; platform: string; url: string }[]; competitors: Competitor[];
  onboarding_step: number; completed: boolean; completed_at?: string | null; updated_at?: string | null;
}
export interface Onboarding { step: number; total_steps: number; completed: boolean; missing: string[]; profile: Profile }
export type CandidatePricingStatus = "public_price_available" | "quote_required" | "not_found";
export type CandidatePricingFindingStatus =
  | "official_public_price" | "reseller_price" | "reported_price"
  | "estimated_price" | "quote_required" | "undisclosed";
export interface CandidatePricingSource {
  url: string;
  title: string;
  provider: string[];
  published_date: string | null;
  source_host: string;
  official_domain_match: boolean;
}
export interface CandidatePricing {
  product_or_service: string;
  pricing_model: "per_unit" | "per_user" | "per_core" | "per_device" | "subscription" | "usage_based" | "tiered" | "custom_quote" | "one_time" | "unknown";
  price: string | null;
  currency: string | null;
  billing_period: string | null;
  unit: string | null;
  pricing_status: CandidatePricingFindingStatus;
  conditions: string | null;
  evidence_quote: string;
  source: CandidatePricingSource;
}
export interface CandidatePricingResearch {
  research_complete: boolean;
  research_status: "complete" | "incomplete_after_retry_limit" | "failed";
  rounds_attempted: number;
  max_rounds: number;
  queries_attempted: { round: number; query?: string; providers_with_results?: string[]; result_count?: number; extraction_error?: string }[];
  unresolved_items: string[];
  note?: string | null;
}
export interface Candidate {
  name: string; website: string | null; reason: string; confidence: number; links: Link[]; evidence_urls: string[];
  pricing_status: CandidatePricingStatus; pricing: CandidatePricing[];
  pricing_research?: CandidatePricingResearch | null; already_tracked: boolean;
}
export type KbStatus = "missing" | "queued" | "building" | "ready" | "partial" | "failed";
export interface CompetitorKb {
  entity_id: string;
  name: string;
  website_domain: string | null;
  status: KbStatus;
  stage: string | null;
  progress: number;
  error_message: string | null;
  page_count: number;
  chunk_count: number;
  built_at: string | null;
  updated_at: string | null;
}
export interface Provenance {
  quote: string;
  source_url: string;
  status: "verified" | "third_party_only";
  as_of: string | null;
  relevance?: "in_scope" | "outside_scope" | "company_wide";
  domain?: string | null;
}
export interface SourcedField extends Provenance {
  value: string;
}
export type PolicyTopic = "delivery" | "returns" | "warranty" | "payment" | "support" | "other";
export interface KbOffering {
  official_name: string;
  category: string;
  doc_url: string;
  quote: string;
  as_of: string | null;
  status?: "verified" | "third_party_only";
  summary?: string | null;
  features?: string[];
  price?: string | null;
  for_whom?: string | null;
  relevance?: "in_scope" | "outside_scope";
  domain?: string | null;
}
export interface KbPlan extends Provenance {
  name: string;
  price: string | null;
  period: string | null;
  includes: string[];
  conflict?: string | null;
}
export interface KbPolicy extends Provenance {
  topic: PolicyTopic;
  summary: string;
  conflict?: string | null;
}
export interface KbConflict {
  about: string;
  claims: { value: string; source_url?: string | null; official?: boolean }[];
}
export type KbTermsCoverageStatus = "official" | "reported" | "partial" | "quote_required" | "not_found";
export type KbTermsCoverageKey = "pricing" | "delivery" | "returns" | "warranty";
export interface KbNews extends Provenance {
  date: string | null;
  headline: string;
  summary: string;
  publisher: string;
}
export interface KbAspectItem {
  id: string;
  label: string;
}
export interface KbAspectFact extends Omit<Provenance, "status"> {
  status: Provenance["status"] | "mock";
  mock?: boolean;
  item: string;
  statement: string;
  date: string | null;
}
export interface KbAspect {
  label: string;
  items: KbAspectItem[];
  facts: KbAspectFact[];
  coverage: Record<string, "official" | "reported" | "not_found">;
  searches: number;
  pages_read: number;
}
export interface KbScope {
  key: string;
  target: string;
  domains: { name: string; keywords: string[] }[];
}
export interface KbTermsPage {
  url: string;
  title: string;
  page_type: string;
}
export interface KbProfile {
  name?: string;
  website: string | null;
  official_domains?: string[];
  markets?: string[];
  description: SourcedField | null;
  tagline?: SourcedField | null;
  key_facts?: {
    founded?: SourcedField | null;
    headquarters?: SourcedField | null;
    employees?: SourcedField | null;
    ceo?: SourcedField | null;
  };
  ownership?: SourcedField | null;
  parent_company: SourcedField | null;
  offerings: KbOffering[];
  pricing_model: SourcedField | null;
  pricing_status?: "public_price_available" | "quote_required" | "not_found";
  terms_coverage?: Partial<Record<KbTermsCoverageKey, KbTermsCoverageStatus>>;
  terms_research?: Partial<Record<KbTermsCoverageKey, { searches: number }>>;
  conflicts?: KbConflict[];
  plans?: KbPlan[];
  policies?: KbPolicy[];
  customer_segments: SourcedField[];
  markets_served: SourcedField[];
  channels?: SourcedField[];
  partners?: SourcedField[];
  claims?: (Provenance & { claim: string; relevance?: "in_scope" | "outside_scope"; domain?: string | null })[];
  recent_news?: KbNews[];
  aspects?: Record<string, KbAspect>;
  ai_accelerator_intelligence?: Record<string, unknown>;
  aspects_by_scope?: Record<string, Record<string, KbAspect>>;
  scope?: KbScope;
  scopes?: Record<string, KbScope>;
  terms_pages_read?: KbTermsPage[];
  evidence_surfaces: Record<string, string[]>;
  profile_basis?: "official" | "mixed" | "third_party";
  fetch_issues?: Record<string, string>;
  known_gaps?: string[];
  build_notes?: string[];
  curated_keys?: string[];
  data_quality_notes?: string[];
  quarantined_mock_facts?: KbAspectFact[];
  seed_sources?: string[];
  not_public?: { aspect: string; item: string; note: string }[];
  socials: { platform: string; url: string }[];
  built_at: string | null;
}
export type CompetitorProfile = KbProfile;
export interface KbSource {
  source_url: string;
  title: string | null;
  source_type: string;
  page_type: string | null;
  fetched_at: string | null;
  chunks: number;
}
export interface CompetitorKnowledge {
  kb_key: string;
  name: string;
  website_domain: string | null;
  markets: string[];
  status: KbStatus;
  profile: KbProfile;
  page_count: number;
  chunk_count: number;
  error_message: string | null;
  built_at: string | null;
  sources: KbSource[];
}
export interface KbPassage {
  id: string;
  chunk_index: number;
  content: string;
  page_type: string | null;
  source_type: string;
  market: string | null;
  language: string | null;
  fetched_at: string | null;
}
export interface KbHit {
  text: string;
  score: number | null;
  source_url: string | null;
  title: string | null;
  source_type: string | null;
  page_type: string | null;
  market: string | null;
  fetched_at: string | null;
}
export interface Doc {
  document_id: string; filename: string; status: string; kind: string; size: { unit: string; value: number } | null;
  mime_type: string | null; size_bytes: number | null; index_progress: number | null; error_message: string | null;
  added_by: string | null; added_at: string | null; used_in_runs: number; guardrail_status: "clean" | "flagged" | "quarantined";
  guardrail_notes: string[]; retrievability: number | null; is_synthetic: boolean;
}
export interface Preview {
  document: Doc; view: "pdf" | "table" | "text" | "unavailable"; text: string | null; truncated: boolean;
  sheets: { name: string; columns: string[]; rows: string[][] }[];
  chunks: { id: string; chunk_index: number; content: string; locator: string | null; flags: string[]; excluded: boolean }[];
  message: string | null;
}
/** What an importer drafts from a website or a PDF. It is shown for review and never saved by the server. */
export interface ProfileDraft {
  profile: {
    name: string | null; aliases: string[]; notes: string | null; products: string[];
    target_customers: string[];
    industry: string | null; markets: string[]; goals: string[];
  };
  links: { platform: string; url: string }[];
  /** Field name to the ids (S1, S2, ...) of the sources that state it. */
  field_sources: Record<string, string[]>;
  gaps: string[];
  warnings: string[];
  warning_items?: { message: string; key: string | null; params: Record<string, string | number> }[];
  sources: { id: string; type: "web_page" | "pdf_page" | "page_metadata"; ref: string; title: string }[];
}
/* ------------------------------------------------------------ company research */

export type ResearchStatus = "queued" | "running" | "done" | "failed" | "cancelled";
export type FactStatus = "suggested" | "approved" | "rejected";
export type FactTier = "own_site" | "own_pdf" | "own_social" | "uploaded_document" | "third_party";
export type FactValueType = "text" | "number" | "date" | "url" | "list";

/** One run of the research agent. The screen polls it while `status` is queued or running. */
export interface ResearchRun {
  id: string; status: ResearchStatus; stage: string | null; input: { seed_url?: string };
  pages_crawled: number; pdfs_read: number; facts_found: number;
  stats: Record<string, any>; warnings: string[]; error: string | null; // eslint-disable-line @typescript-eslint/no-explicit-any
  created_at: string; started_at: string | null; finished_at: string | null;
}
export interface ResearchFact {
  id: string; category: string; proposed_category: string | null; key: string; key_label_en: string | null; key_label_ar: string | null;
  value: string; value_type: FactValueType; source_tier: FactTier; source_url: string; pdf_page: number | null; quote: string;
  observed_at: string; confidence: "high" | "medium" | "low"; status: FactStatus; conflict_group: string | null;
  run_id: string | null; edited_by_user: boolean; created_at: string; updated_at: string;
}
/** Facts of one key that disagree, shown together. */
export interface FactConflict { conflict_group: string; key: string; facts: ResearchFact[] }
export interface FactCategory { category: string; label_en: string; label_ar: string; facts: ResearchFact[]; conflicts: FactConflict[] }
export interface FactsGrouped { total: number; categories: FactCategory[] }
export interface FactsFilter { status?: FactStatus[]; category?: string[]; source_tier?: FactTier[] }
export type Dict = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

export interface StreamEvent { type: "step" | "delta" | "answer" | "error"; data: Dict }

/* ---------------------------------------------------------------- Ask Edrak */

/** Where an answer comes from. Decided by the server from what the answer cites, not by the model. */
export type ChatLabel = "brief" | "workspace" | "company" | "documents" | "web_unverified" | "conversation" | "not_covered" | "declined";
export type ChatSourceKind = "brief" | "workspace" | "company" | "documents" | "web";
/** One cited source. `tag` is what the answer text shows in brackets: E12, B3:E4, P, CF2, D1, W1, C1, A1. */
export interface ChatSource {
  tag: string; kind: ChatSourceKind; title: string; excerpt: string; url?: string | null;
  brief_id?: string | null; brief_no?: number | null; display_no?: number | null;
}
export interface ChatAnswer {
  message_id?: string; answer: string; label: ChatLabel; kinds: ChatSourceKind[]; cited: number[]; metric_uids: string[];
  sources: ChatSource[]; notes: string[]; proposal: string | null; follow_ups: string[]; steps?: { tool: string; input: string }[];
  latency_ms?: number;
}
export interface ChatThreadRow {
  id: string; scope: string; brief_id: string | null; card_key: string | null; signal_id: string | null; title: string | null;
  created_at: string; updated_at: string; message_count: number; last_question: string | null;
}
export interface ChatMessageRow {
  id: string; role: "user" | "assistant"; content: string; created_at: string; rating: "up" | "down" | null;
  label: ChatLabel | null; kinds: ChatSourceKind[]; sources: ChatSource[]; follow_ups: string[]; notes: string[]; proposal: string | null;
}
export interface NewThread { scope: "workspace" | "brief" | "card" | "signal"; brief_id?: string; card_key?: string; signal_id?: string }

/* ---------------------------------------------------------------- endpoints */

export const edrak = {
  usageOverview: (range: UsageRange) => req<UsageOverview>("GET", `/usage/overview?range=${range}`),
  usageRuns: (range: UsageRange, q: { sort?: string; status?: string; page?: number } = {}) => {
    const params = new URLSearchParams({ range, sort: q.sort ?? "started", page: String(q.page ?? 1) });
    if (q.status) params.set("status", q.status);
    return req<UsageRuns>("GET", `/usage/runs?${params}`);
  },
  usageRun: (id: string) => req<UsageRunDetail>("GET", `/usage/runs/${encodeURIComponent(id)}`),
  onboarding: () => req<Onboarding>("GET", "/onboarding"),
  saveOnboarding: (patch: Dict) => req<Onboarding>("PUT", "/onboarding", patch),
  completeOnboarding: () => req<Onboarding>("POST", "/onboarding/complete"),
  discover: (limit = 5) => req<Candidate[]>("POST", "/entities/discover", { limit }),
  buildCompetitorKb: (entityIds?: string[], force = false) =>
    req<CompetitorKb[]>("POST", "/competitor-kb/build", { entity_ids: entityIds, force }),
  competitorKbStatus: () => req<CompetitorKb[]>("GET", "/competitor-kb/status"),
  competitorKnowledge: (entityId: string) =>
    req<CompetitorKnowledge>("GET", `/competitor-kb/${encodeURIComponent(entityId)}`),
  competitorKbPassages: (entityId: string, sourceUrl: string) =>
    req<KbPassage[]>("GET", `/competitor-kb/${encodeURIComponent(entityId)}/passages?url=${encodeURIComponent(sourceUrl)}`),
  competitorKbSearch: (entityId: string, query: string, k = 8) =>
    req<KbHit[]>("GET", `/competitor-kb/${encodeURIComponent(entityId)}/search?q=${encodeURIComponent(query)}&k=${k}`),

  importFromUrl: (url: string) => req<ProfileDraft>("POST", "/company/profile/import/url", { url }),
  importFromPdf: (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return req<ProfileDraft>("POST", "/company/profile/import/pdf", fd);
  },
  importFromJson: (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    return req<ProfileDraft>("POST", "/company/profile/import/json", fd);
  },

  researchRuns: (limit = 1) => req<ResearchRun[]>("GET", `/company/research/runs?limit=${limit}`),
  /** Starts a run. Without `seedUrl` the company's saved website is read. 409 `run_active` carries the running run's id. */
  startResearch: (seedUrl?: string) => req<ResearchRun>("POST", "/company/research/runs", seedUrl ? { seed_url: seedUrl } : {}),
  cancelResearch: (id: string) => req<ResearchRun>("POST", `/company/research/runs/${id}/cancel`),
  researchFacts: (filter: FactsFilter = {}) => {
    const q = new URLSearchParams();
    (Object.entries(filter) as [string, string[] | undefined][]).forEach(([k, values]) => values?.forEach((v) => q.append(k, v)));
    return req<FactsGrouped>("GET", `/company/facts${q.size ? `?${q}` : ""}`);
  },
  setFactStatus: (id: string, status: "approved" | "rejected") => req<ResearchFact>("PATCH", `/company/facts/${id}`, { status }),
  /** Changes the value; the server marks the fact as edited and approves it. */
  editFact: (id: string, value: string, valueType?: FactValueType) =>
    req<ResearchFact>("PATCH", `/company/facts/${id}`, valueType ? { value, value_type: valueType } : { value }),
  bulkFacts: (ids: string[], action: "approve" | "reject") =>
    req<{ action: string; updated: string[]; not_found: string[] }>("POST", "/company/facts/bulk", { ids, action }),

  dataSources: () => req<DataSources>("GET", "/company/data-sources"),
  saveDatabase: (body: { connection_uri?: string; allowed_tables: string[]; description: string; password: string }) =>
    req<DataSources>("PUT", "/company/data-sources/database", body),
  saveRestApi: (body: { base_url: string; openapi_spec_url?: string; auth_headers?: Record<string, string>; clear_auth: boolean; description: string; password: string }) =>
    req<DataSources>("PUT", "/company/data-sources/rest-api", body),
  useDemoSources: (password: string) => req<DataSources>("POST", "/company/data-sources/demo", { password }),
  testDataSource: (kind: "database" | "rest_api") => req<SourceTest>("POST", `/company/data-sources/${kind}/test`),
  removeDataSource: (kind: "database" | "rest_api") => req<DataSources>("DELETE", `/company/data-sources/${kind}`),

  documents: () => req<Doc[]>("GET", "/documents"),
  upload: (files: File[]) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    return req<{ documents: Doc[]; errors: { filename: string; code: string; message: string }[] }>("POST", "/documents", fd);
  },
  removeDocument: (id: string) => req("DELETE", `/documents/${id}`),
  retryDocument: (id: string) => req<Doc>("POST", `/documents/${id}/retry`),
  preview: (id: string) => req<Preview>("GET", `/documents/${id}/preview`),
  fileUrl: (id: string, download = false) => apiUrl(`/documents/${id}/file${download ? "?download=1" : ""}`),

  home: () => req<Dict>("GET", "/home"),
  reports: (q = "") => req<Dict[]>("GET", `/reports${q}`),
  compare: (a: string, b: string) => req<Dict>("GET", `/reports/compare?a=${a}&b=${b}`),
  decisions: () => req<Dict[]>("GET", "/decisions"),
  notifications: () => req<{ items: Dict[]; unread: number }>("GET", "/notifications"),
  readNotifications: (id?: string) => req("POST", `/notifications/read${id ? `?notification_id=${id}` : ""}`),
  search: (q: string) => req<Record<string, Dict[]>>("GET", `/search?q=${encodeURIComponent(q)}`),
  settings: () => req<Dict>("GET", "/settings"),
  saveSettings: (body: Dict) => req<Dict>("PUT", "/settings", body),

  entities: (kind?: string) => req<Dict[]>("GET", `/entities${kind ? `?kind=${kind}` : ""}`),
  createEntity: (body: Dict) => req<Dict>("POST", "/entities", body),
  track: (id: string, tracked: boolean) => req("POST", `/entities/${id}/track?tracked=${tracked}`),
  refreshLinks: (id: string) => req<Dict>("POST", `/entities/${id}/links/refresh`),

  monitors: () => req<Dict[]>("GET", "/monitors"),
  saveMonitor: (body: Dict, id?: string) => req<Dict>(id ? "PUT" : "POST", id ? `/monitors/${id}` : "/monitors", body),
  deleteMonitor: (id: string) => req("DELETE", `/monitors/${id}`),
  runMonitor: (id: string) => req<{ analysis_id: string }>("POST", `/monitors/${id}/run-now`),
  alerts: () => req<{ alerts: Dict[]; digests: Dict[] }>("GET", "/alerts"),
  actOnAlert: (id: string, action: string) => req<Dict>("POST", `/alerts/${id}`, { action }),
  readAllAlerts: () => req("POST", "/alerts/read-all"),

  review: (id: string, decision: string, tasks: Dict[] = [], note?: string) =>
    req("POST", `/analyses/${id}/review`, { decision, tasks, note }),
  pause: (id: string) => req("POST", `/analyses/${id}/pause`),
  resume: (id: string) => req("POST", `/analyses/${id}/resume`),
  notifyInstead: (id: string) => req("POST", `/analyses/${id}/notify-instead`),

  quality: (briefId: string) => req<Dict>("GET", `/briefs/${briefId}/quality`),
  briefRevisions: (briefId: string) => req<BriefRevision[]>("GET", `/briefs/${briefId}/revisions`),
  exportUrl: (briefId: string, format: string, version?: number) =>
    apiUrl(`/briefs/${briefId}/export?format=${format}&lang=${uiLang()}${version === undefined ? "" : `&version=${version}`}`),
  reviewBrief: (briefId: string, action: string, note?: string) => req<Dict>("POST", `/briefs/${briefId}/review`, { action, note }),
  recordDecision: (briefId: string, body: Dict) => req<Dict>("POST", `/briefs/${briefId}/decision`, body),
  undoDecision: (briefId: string) => req("DELETE", `/briefs/${briefId}/decision`),
  deleteBrief: (briefId: string) => req<{ status: string }>("DELETE", `/briefs/${briefId}`),
  evidence: (briefId: string) => req<Dict[]>("GET", `/briefs/${briefId}/evidence`),
  annotate: (briefId: string, body: Dict) => req("POST", `/briefs/${briefId}/annotations`, body),

  actionPlans: (briefId: string) => req<ActionPlanRow[]>("GET", `/briefs/${briefId}/action-plans`),
  createActionPlan: (briefId: string, optionKey: string, note?: string) =>
    req<{ plan_id: string; status: string }>("POST", `/briefs/${briefId}/action-plan`, { option_key: optionKey, note }),
  actionPlan: (planId: string) => req<ActionPlanRow>("GET", `/action-plans/${planId}`),
  saveActionPlan: (planId: string, document: ActionPlanDoc, note?: string) => req<ActionPlanRow>("PUT", `/action-plans/${planId}`, { document, note }),
  regenerateActionPlan: (planId: string, optionKey: string, note?: string) =>
    req<{ plan_id: string; status: string }>("POST", `/action-plans/${planId}/regenerate`, { option_key: optionKey, note }),
  approveActionPlan: (planId: string, body: { title?: string; rationale?: string } = {}) =>
    req<Dict>("POST", `/action-plans/${planId}/approve`, body),

  cardVersions: (briefId: string, cardKey: string) => req<Dict[]>("GET", `/briefs/${briefId}/cards/${encodeURIComponent(cardKey)}/versions`),
  challengeCard: (briefId: string, cardKey: string, body: { source: "user" | "web"; text: string; url?: string; title?: string; entity?: string }) =>
    req<ChallengeResult>("POST", `/briefs/${briefId}/cards/${encodeURIComponent(cardKey)}/challenge`, body),

  /**
   * Streams an answer in any scope: `step` events while tools run, `delta` chunks of the checked answer, then one
   * `answer` (or one `error`). Pass an AbortSignal to stop; a stopped answer is not stored.
   */
  streamAsk: async (thread: string, content: string, onEvent: (e: StreamEvent) => void,
                    opts: { signal?: AbortSignal; regenerate?: boolean } = {}): Promise<void> => {
    const res = await fetch(apiUrl(`/chat/threads/${thread}/stream`), {
      method: "POST", credentials: "include", headers: langHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ content, regenerate: !!opts.regenerate }), signal: opts.signal,
    });
    if (!res.ok || !res.body) {
      let detail: unknown = res.statusText;
      try { detail = (await res.json()).detail; } catch { /* not JSON */ }
      throw new HttpError(res.status, detail);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let cut: number;
      while ((cut = buffer.indexOf("\n\n")) >= 0) {
        const block = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        const data = block.split("\n").find((l) => l.startsWith("data: "));
        if (!data) continue;
        try {
          const parsed = JSON.parse(data.slice(6)) as { type: StreamEvent["type"]; data: Dict };
          onEvent({ type: parsed.type, data: parsed.data });
        } catch { /* skip a malformed block */ }
      }
    }
  },

  newThread: (scope: NewThread) => req<{ thread_id: string }>("POST", "/chat/threads", scope),
  /** The person's conversations: `scope: "workspace"` for the global panel, `briefId` for one brief's chats. */
  threads: (opts: { scope?: "workspace" | "brief"; briefId?: string; limit?: number } = {}) => {
    const q = new URLSearchParams();
    if (opts.scope) q.set("scope", opts.scope);
    if (opts.briefId) q.set("brief_id", opts.briefId);
    if (opts.limit) q.set("limit", String(opts.limit));
    return req<ChatThreadRow[]>("GET", `/chat/threads${q.size ? `?${q}` : ""}`);
  },
  messages: (thread: string) =>
    req<{ thread: { id: string; scope: string; brief_id: string | null; card_key: string | null; signal_id: string | null; title: string | null }; messages: ChatMessageRow[] }>(
      "GET", `/chat/threads/${thread}/messages`),
  /** One answer without streaming (same pipeline as streamAsk). */
  ask: (thread: string, content: string) => req<ChatAnswer & { content: string }>("POST", `/chat/threads/${thread}/messages`, { content }),
  renameThread: (thread: string, title: string) => req<{ thread_id: string; title: string }>("PATCH", `/chat/threads/${thread}`, { title }),
  deleteThread: (thread: string) => req<void>("DELETE", `/chat/threads/${thread}`),
  rateAnswer: (messageId: string, rating: "up" | "down", reason?: string) =>
    req<{ message_id: string; rating: string }>("POST", `/chat/messages/${messageId}/feedback`, { rating, reason }),
};
