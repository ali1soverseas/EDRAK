/**
 * App-level types: everything the UI needs that the shared contracts do not define.
 *
 * Contract objects (BusinessRequest, WorkerResult, VerificationResult, ...) come from
 * the generated ./contracts file and are never re-declared here. Types in this file
 * either wrap contract objects or describe app-only data (users, company setup,
 * analysis rows, run progress, brief layout). See edrak-ui-handoff/docs/
 * mvp_screens_to_tables.md for which table each one maps to.
 */
import type {
  BusinessRequest,
  Evidence,
  EvidenceRelation,
  Finding,
  FindingCheckStatus,
  FindingVerdict,
  OrchestrationResult,
  ResearchPlan,
  UseCase,
  VerificationResult,
  WorkerResult,
  WorkerType,
} from "./contracts";

export type Lang = "en" | "ar";

/* ------------------------------------------------------------------ session */

export interface User {
  user_id: string;
  email: string;
  name: string;
  /** Free text such as "Head of Strategy". Roles are not part of the MVP. */
  title: string | null;
}

export interface Workspace {
  workspace_id: string;
  name: string;
}

export interface Session {
  user: User;
  workspace: Workspace;
  onboarding_complete?: boolean;
  onboarding_step?: number;
}

/* ------------------------------------------------------------ company setup */

export type Industry = "fintech" | "saas" | "retail" | "logistics" | "other";

export type SocialPlatform = "facebook" | "instagram" | "x" | "youtube" | "linkedin";

export interface CompanyLink {
  link_id: string;
  platform: SocialPlatform;
  url: string;
}

export type DocumentStatus = "indexed" | "indexing" | "failed";

export interface CompanyDocument {
  document_id: string;
  filename: string;
  /** "14 pages", "3,420 rows". Null until the file has been read. */
  size: { unit: "pages" | "rows" | "kb"; value: number } | null;
  status: DocumentStatus;
}

/** Fields the company form edits. Maps to company_profiles and company_links. */
export interface CompanyFields {
  name: string;
  /** Contract: CompanyProfile.aliases */
  aliases: string[];
  industry: Industry | null;
  /** Contract: CompanyProfile.notes */
  description: string;
  /** Contract: CompanyProfile.products */
  offerings: string[];
  markets: string[];
  strategic_goals: string;
  website: string;
  socials: CompanyLink[];
}

export interface CompanySetup extends CompanyFields {
  documents: CompanyDocument[];
  /** False until the person has saved the form once. */
  completed: boolean;
}

/* ----------------------------------------------------------- analysis form */

export type SourceToggle =
  | "internal_files"
  | "competitor_web"
  | "news_open_data"
  | "reviews_social";

export type TargetCustomers = "smes" | "enterprise" | "both";

/** Keys for the "what to look at" chips. Mapped to plain-language focus areas on submit. */
export type FocusKey =
  | "features"
  | "pricing"
  | "positioning"
  | "sentiment"
  | "demand"
  | "regulation"
  | "competition"
  | "customers";

/** Flat form state for the New analysis screen. Which fields show depends on use_case. */
export interface AnalysisForm {
  use_case: UseCase;
  goal: string;
  /** Competitors: the same field and name in every use case. */
  competitors: string[];
  /** Target markets, comma separated. */
  market: string;
  /** Proposed offering (product launch). */
  offering: string;
  /** Customer groups, comma separated (the same words as the company profile). */
  target_customers: string | null;
  focus: FocusKey[];
  time_window_days: number | null;
  sources: Record<SourceToggle, boolean>;
  repeat_weekly: boolean;
}

/* ---------------------------------------------------------------- analyses */

export type AnalysisStatus =
  | "draft"
  | "planning"
  | "awaiting_approval"
  | "running"
  | "awaiting_review"
  | "paused"
  | "completed"
  | "partial"
  | "failed"
  | "cancelled";

/** One row of the Analyses list. */
export interface AnalysisSummary {
  /** Equals the contract request_id (the run id). */
  analysis_id: string;
  title: string;
  use_case: UseCase;
  status: AnalysisStatus;
  /** ISO time the row last changed (plan drafted, run started, brief written, draft saved). */
  updated_at: string;
  repeat_weekly: boolean;
  tasks_total: number;
  tasks_done: number;
  tasks_failed: number;
  brief_id: string | null;
  brief_no: number | null;
  /** Verification passed on a completed run. */
  verified: boolean;
}

/** What Plan review needs. */
export interface AnalysisDetail {
  analysis_id: string;
  title: string;
  status: AnalysisStatus;
  request: BusinessRequest;
  plan: ResearchPlan | null;
  form: AnalysisForm;
  rejection_reason: string | null;
  /** Workers the person allowed, by the source toggles. */
  allowed_sources: SourceToggle[];
}

/* ---------------------------------------------------------------- live run */

export type RunStage = "plan" | "dispatch" | "workers" | "verify" | "review" | "synthesize" | "brief";

export type RunState = "running" | "awaiting_review" | "paused" | "completed" | "partial" | "failed" | "cancelled";

export type TaskState = "queued" | "running" | "done" | "failed";

export interface RunTaskView {
  task_id: string;
  worker: WorkerType;
  state: TaskState;
  /** 0 to 100 */
  progress: number;
  sources: number;
  /** The current activity line. Text written by the worker. */
  activity: string;
  activity_key?: string | null;
  activity_params?: Record<string, string | number>;
  log: Array<{ at: string; text: string; key?: string; text_key?: string; params?: Record<string, string | number> }>;
  error: string | null;
}

export type RunEventKind = "info" | "gap" | "replan" | "failure" | "decision";

export interface RunEvent {
  event_id: string;
  at: string;
  /** "supervisor" for control-plane events, otherwise the worker or stage. */
  source: "supervisor" | WorkerType | "verification" | "cross_signal" | "decision_analysis" | string;
  kind: RunEventKind;
  message: string;
  message_key?: string | null;
  message_params?: Record<string, string | number>;
  /** Extra callout under the message (a re-plan, or a Supervisor decision). */
  callout: { text: string; highlight: string | null; text_key?: string | null; text_params?: Record<string, string | number> } | null;
}

export interface RunView {
  analysis_id: string;
  title: string;
  use_case: UseCase;
  state: RunState;
  stage: RunStage;
  approved_at: string;
  approved_by: string;
  started_at: string;
  finished_at: string | null;
  /** Time spent at checkpoint 2 in decided reviews. Not run time. */
  paused_ms?: number;
  /** When the open checkpoint-2 review started, or null. */
  paused_since?: string | null;
  tasks: RunTaskView[];
  events: RunEvent[];
  verification: "waiting" | "running" | "done";
  /** What verification is doing while it runs. The backend sends these. */
  verification_activity?: string;
  verification_activity_key?: string | null;
  verification_activity_params?: Record<string, string | number>;
  verification_progress?: number;
  verification_log?: Array<{ at: string; text: string; key?: string; params?: Record<string, string | number> }>;
  brief_id: string | null;
  /** Checkpoint 2: what the person reviews while the run waits. */
  review?: RunReview | null;
  notify_instead?: boolean;
}

export interface FindingReviewCard {
  finding_id: string;
  claim: string;
  worker: string;
  why_it_matters: string;
  strategic_impact: "high" | "medium" | "low";
  verification_status: string;
  evidence: Array<{
    source_url?: string;
    source_title?: string;
    published_at?: string;
    excerpt?: string;
    excerpt_original?: string;
    verification_status?: string;
  }>;
}

export interface RunReview {
  review_id: string;
  round: number;
  verification_status: string;
  summary: string;
  summary_key?: string | null;
  summary_params?: Record<string, string | number>;
  findings_total: number;
  findings_verified: number;
  findings_weak: number;
  missing_information: string[];
  /** The same gaps, grouped by claim and written for the reviewer. Absent on older runs. */
  missing_notes?: Array<{ subject: string; text: string; worker?: string }>;
  conflicts: string[];
  failures: string[];
  proposed_tasks: Array<{ task_id: string; worker: string; goal: string; focus: string }>;
  replans_done: number;
  can_replan: boolean;
  recommended: "continue" | "replan" | "stop";
  findings?: FindingReviewCard[];
}

/* ------------------------------------------------------------------- brief */

/** Inline text with highlights and evidence chips. Built by the brief layout layer. */
export type RichSegment =
  | { t: "text"; text: string; text_key?: string; text_params?: Record<string, string | number> }
  | { t: "mark"; text: string }
  | { t: "ev"; worker: WorkerType; evidence_id: string };

export interface BriefSummaryText {
  found: RichSegment[];
  matters: RichSegment[];
  options: RichSegment[];
  /** A short limits statement shown under the headline on a verified brief. */
  limits: string | null;
  limits_key?: string | null;
  limits_params?: Record<string, string | number>;
}

export interface BriefOption {
  option_id: string;
  key: "A" | "B" | "C";
  title: string;
  description: string;
  supported_by: string;
  would_change_if: string;
}

/** The cross-signal hypothesis and synthesis structure. */
export interface BriefSynthesis {
  statement: string;
  statement_key?: string | null;
  statement_params?: Record<string, string | number>;
  highlight: string;
  /** Support line, for example "A hypothesis backed by four independent lines of evidence." */
  support: string;
  patterns?: string[];
  support_key?: string | null;
  support_params?: Record<string, string | number>;
  themes?: string[];
  impacts?: string[];
  signals?: Array<{
    signal_id?: string;
    title: string;
    signal?: string;
    description: string;
    tension_or_alignment?: string;
    confidence?: number;
    primary_domains?: string[];
  }>;
}

export type SourceNoteKind =
  | "your_data"
  | "primary"
  | "vendor_claim"
  | "opinion"
  | "open_data"
  | "news"
  | "thin";

export type Reliability = 1 | 2 | 3;

export interface BriefEvidence {
  /** The number in the E-chip. Unique within the brief. */
  display_no: number;
  evidence: Evidence;
  worker: WorkerType;
  task_id: string;
  attempt: number;
  reliability: Reliability;
  note: SourceNoteKind;
  /** Internal when it is the person's own file, external otherwise. */
  origin: "internal" | "external";
}

export interface BriefEvidenceRef {
  display_no: number;
  relation: EvidenceRelation;
  /** Key into Brief.evidence_by_key. */
  key: string;
}

export interface BriefFinding {
  finding: Finding;
  worker: WorkerType;
  verdict: FindingVerdict | null;
  status: FindingCheckStatus | "unchecked";
  reliability: Reliability;
  refs: BriefEvidenceRef[];
}

export interface BriefLens {
  worker: WorkerType;
  result: WorkerResult | null;
  failed: boolean;
  findings: BriefFinding[];
  source_count: number;
}

export interface BriefGap {
  text: string;
  /** "verification" when it comes from the verifier's missing information. */
  reported_by: WorkerType | "verification";
}

export interface Brief {
  brief_id: string;
  brief_no: number;
  analysis_id: string;
  /** The analysis name, for the breadcrumb. */
  analysis_title: string;
  /** The brief's headline question. */
  title: string;
  use_case: UseCase;
  created_at: string;
  requested_by: string;
  partial: boolean;
  request: BusinessRequest;
  orchestration: OrchestrationResult;
  verification: VerificationResult;
  summary: BriefSummaryText;
  lenses: BriefLens[];
  evidence: BriefEvidence[];
  options: BriefOption[];
  gaps: BriefGap[];
  next_steps: string[];
  synthesis: BriefSynthesis | null;
}

/** Key for looking an evidence item up. Evidence ids are only unique within one result. */
export function evidenceKey(worker: WorkerType, evidenceId: string): string {
  return `${worker}:${evidenceId}`;
}

export type { UseCase, WorkerType };
