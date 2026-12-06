/** Formatting, labels and plain-language text for the Usage tab. Pure functions, unit-tested. */
import type { Insight, Kpi, UsageKpis } from "../types/usage";

export type Lx = (en: string, ar: string) => string;

/* ------------------------------------------------------------------ numbers */

/** "$12.30", "$0.42", "$0.0042", "$1.2k". `null` is "—": unknown is never shown as $0. */
export function money(value: number | null | undefined, estimated = false): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  const abs = Math.abs(value);
  let text: string;
  if (abs === 0) text = "$0";
  else if (abs >= 1000) text = `$${(value / 1000).toFixed(abs >= 10000 ? 0 : 1)}k`;
  else if (abs >= 1) text = `$${value.toFixed(2)}`;
  else if (abs >= 0.01) text = `$${value.toFixed(2)}`;
  else text = `$${value.toPrecision(2).replace(/\.?0+$/, "")}`;
  return estimated ? `≈${text}` : text;
}

/** 15.7M, 429k, 980. */
export function compact(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  const abs = Math.abs(value);
  if (abs >= 1e9) return `${(value / 1e9).toFixed(1)}B`;
  if (abs >= 1e6) return `${(value / 1e6).toFixed(1)}M`;
  if (abs >= 1e4) return `${Math.round(value / 1e3)}k`;
  if (abs >= 1e3) return `${(value / 1e3).toFixed(1)}k`;
  return String(Math.round(value));
}

/** 850ms, 48s, 17m 34s, 2h 05m. */
export function duration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return "—";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${String(s % 60).padStart(2, "0")}s`;
  return `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, "0")}m`;
}

/** 0.907 -> "91%". */
export function pct(ratio: number | null | undefined, digits = 0): string {
  if (ratio === null || ratio === undefined || Number.isNaN(ratio)) return "—";
  return `${(ratio * 100).toFixed(digits)}%`;
}

/** "+12%", "−8%", "0%". */
export function signedPct(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "";
  const rounded = Math.round(value);
  if (rounded === 0) return "0%";
  return `${rounded > 0 ? "+" : "−"}${Math.abs(rounded)}%`;
}

/** Quality scores are 0–1; people read them as a score out of 100. */
export function score(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  return String(Math.round(value * 100));
}

/* ------------------------------------------------------------------ KPI semantics */

export type KpiKey = keyof UsageKpis;

/** Which direction is good news. Cost going up is bad; quality going up is good. */
export const GOOD_WHEN: Record<KpiKey, "up" | "down" | "neutral"> = {
  spend: "down",
  runs: "neutral",
  cost_per_run: "down",
  tokens: "neutral",
  llm_calls: "neutral",
  avg_duration_ms: "down",
  success_rate: "up",
  avg_quality: "up",
  error_rate: "down",
  p95_latency_ms: "down",
};

export function deltaTone(key: KpiKey, kpi: Kpi): "good" | "bad" | "flat" {
  const delta = kpi.delta_pct;
  if (delta === null || Math.abs(delta) < 1 || GOOD_WHEN[key] === "neutral") return "flat";
  const up = delta > 0;
  return (GOOD_WHEN[key] === "up") === up ? "good" : "bad";
}

export function formatKpi(key: KpiKey, kpi: Kpi): string {
  const v = kpi.value;
  switch (key) {
    case "spend":
    case "cost_per_run":
      return money(v, kpi.estimated);
    case "tokens":
    case "llm_calls":
    case "runs":
      return compact(v);
    case "avg_duration_ms":
    case "p95_latency_ms":
      return duration(v);
    case "success_rate":
      return pct(v);
    case "error_rate":
      return pct(v, 1);
    case "avg_quality":
      return v === null ? "—" : `${score(v)}/100`;
  }
}

/* ------------------------------------------------------------------ labels */

const AGENTS: Record<string, [string, string]> = {
  orchestrator: ["Supervisor", "المشرف"],
  competitor: ["Competitor intelligence", "تحليل المنافسين"],
  market: ["Market intelligence", "تحليل السوق"],
  internal: ["Internal intelligence", "التحليل الداخلي"],
  customer_trends: ["Customer trends", "اتجاهات العملاء"],
  verification: ["Verification", "التحقق"],
  metrics: ["Metrics", "المؤشرات"],
  cross_signal: ["Cross-signal", "الإشارات المتقاطعة"],
  decision_analysis: ["Decision analysis", "تحليل القرار"],
  default: ["General", "عام"],
};

const FEATURES: Record<string, [string, string]> = {
  pipeline: ["Analysis runs", "تشغيلات التحليل"],
  chat: ["Ask Edrak", "اسأل إدراك"],
  company_research: ["Company research", "بحث الشركة"],
  competitor_kb: ["Competitor knowledge base", "قاعدة معرفة المنافسين"],
  profile_import: ["Profile import", "استيراد الملف"],
  watchlist: ["Watchlist", "قائمة المتابعة"],
  action_plan: ["Action plans", "خطط العمل"],
  briefs: ["Briefs", "التقارير"],
  monitors: ["Monitors", "المراقبة"],
  documents: ["Documents", "المستندات"],
  other: ["Other", "أخرى"],
};

const METRICS: Record<string, [string, string]> = {
  quality_score: ["Overall quality", "الجودة الإجمالية"],
  citation_coverage: ["Findings with a source", "نتائج موثّقة بمصدر"],
  groundedness: ["Verified findings", "نتائج متحقق منها"],
  evidence_quality_high: ["High-quality evidence", "أدلة عالية الجودة"],
  source_diversity: ["Source variety", "تنوع المصادر"],
  internal_relevance: ["Internal data relevance", "ملاءمة البيانات الداخلية"],
  metric_grounding: ["Numbers matched to source", "أرقام مطابقة للمصدر"],
  required_coverage: ["Required figures covered", "تغطية الأرقام المطلوبة"],
  judge_faithfulness: ["Judge: faithfulness", "المُقيِّم: الأمانة"],
  judge_answer_relevance: ["Judge: answers the question", "المُقيِّم: ملاءمة الإجابة"],
  guardrail_issues: ["Guardrail issues", "مشكلات الضوابط"],
  conflicts_open: ["Open conflicts", "تعارضات مفتوحة"],
};

const USE_CASES: Record<string, [string, string]> = {
  competitive_intelligence: ["Competitive intelligence", "الاستخبارات التنافسية"],
  market_entry_expansion: ["Market entry", "دخول السوق"],
  product_launch: ["Product launch", "إطلاق منتج"],
};

const pick = (table: Record<string, [string, string]>, key: string, L: Lx, fallback?: string) => {
  const hit = table[key];
  return hit ? L(hit[0], hit[1]) : (fallback ?? key.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase()));
};

export const agentLabel = (key: string, L: Lx) => pick(AGENTS, key, L);
export const featureLabel = (key: string, L: Lx) => pick(FEATURES, key, L);
export const metricLabel = (key: string, L: Lx) => pick(METRICS, key, L);
export const useCaseLabel = (key: string | null, L: Lx) => (key ? pick(USE_CASES, key, L) : "—");
/** Count metrics are not 0–1 scores. */
export const isCountMetric = (key: string) => key === "guardrail_issues" || key === "conflicts_open";

/** "nvidia/nemotron-3.5-super-vl-120b-a12b" -> "nemotron-3.5-super-vl-120b-a12b". */
export const modelLabel = (model: string) => model.split("/").pop() ?? model;

/* ------------------------------------------------------------------ glossary */

export const GLOSSARY: Record<string, [string, string]> = {
  spend: [
    "What the AI models cost in this period. ≈ means part of it is estimated from token counts because the model has no price in Langfuse.",
    "تكلفة نماذج الذكاء الاصطناعي في هذه الفترة. تعني ≈ أن جزءًا منها تقديري من عدد الرموز لأن النموذج بلا سعر في Langfuse.",
  ],
  runs: ["Analyses that started in this period.", "التحليلات التي بدأت في هذه الفترة."],
  cost_per_run: ["Average AI cost of one analysis run.", "متوسط تكلفة الذكاء الاصطناعي لتشغيل تحليل واحد."],
  tokens: [
    "Tokens are the pieces of text the AI reads and writes — roughly ¾ of a word each. Cost grows with tokens.",
    "الرموز هي أجزاء النص التي يقرؤها الذكاء الاصطناعي ويكتبها — نحو ¾ كلمة لكل رمز. تزداد التكلفة بزيادتها.",
  ],
  llm_calls: ["How many times an agent asked an AI model something.", "عدد المرات التي سأل فيها وكيلٌ نموذجَ ذكاء اصطناعي."],
  avg_duration_ms: [
    "Average time from start to finished brief, leaving out time spent waiting for your review.",
    "متوسط الوقت من البداية حتى اكتمال التقرير، دون احتساب وقت انتظار مراجعتك.",
  ],
  success_rate: ["Share of finished runs that delivered a brief (complete or partial).", "نسبة التشغيلات المنتهية التي قدّمت تقريرًا (كاملًا أو جزئيًا)."],
  avg_quality: [
    "EDRAK's automatic quality check of each brief: sources cited, findings verified, figures matched. Out of 100.",
    "فحص الجودة التلقائي في إدراك لكل تقرير: المصادر والتحقق ومطابقة الأرقام. من 100.",
  ],
  error_rate: ["Share of AI calls that failed (timeouts, provider errors).", "نسبة استدعاءات الذكاء الاصطناعي التي فشلت."],
  p95_latency_ms: [
    "95% of AI calls answered within this time. A high number means some agents keep people waiting.",
    "95% من استدعاءات الذكاء الاصطناعي أجابت خلال هذا الوقت.",
  ],
};

/* ------------------------------------------------------------------ insights */

const num = (v: unknown): number => (typeof v === "number" ? v : Number(v ?? 0));
const str = (v: unknown): string => (typeof v === "string" ? v : "");

/** One plain-language sentence for an insight from /api/usage/overview. */
export function insightText(insight: Insight, L: Lx): string {
  const p = insight.params;
  switch (insight.id) {
    case "spend_change": {
      const up = num(p.pct) > 0;
      const amount = `${Math.abs(Math.round(num(p.pct)))}%`;
      return up
        ? L(`AI spend is up ${amount} on the previous period.`, `ارتفع إنفاق الذكاء الاصطناعي ${amount} مقارنة بالفترة السابقة.`)
        : L(`AI spend is down ${amount} on the previous period.`, `انخفض إنفاق الذكاء الاصطناعي ${amount} مقارنة بالفترة السابقة.`);
    }
    case "top_agent": {
      const agent = agentLabel(str(p.agent), L);
      const share = pct(num(p.share));
      // Only mention the earlier share when it moved by 3 points or more.
      const moved = p.prev_share !== null && p.prev_share !== undefined && Math.abs(num(p.share) - num(p.prev_share)) >= 0.03;
      const prev = moved ? pct(num(p.prev_share)) : null;
      return prev
        ? L(`${agent} accounts for ${share} of spend (was ${prev}).`, `يستحوذ ${agent} على ${share} من الإنفاق (كان ${prev}).`)
        : L(`${agent} accounts for ${share} of spend.`, `يستحوذ ${agent} على ${share} من الإنفاق.`);
    }
    case "costly_run":
      return L(
        `“${str(p.title)}” cost ${num(p.multiple)}× a typical run.`,
        `كلّف «${str(p.title)}» ${num(p.multiple)} أضعاف التشغيل المعتاد.`,
      );
    case "errors": {
      const rate = pct(num(p.rate), 1);
      const agent = p.agent ? agentLabel(str(p.agent), L) : null;
      return agent
        ? L(`${rate} of AI calls failed, most of them in ${agent}.`, `فشل ${rate} من استدعاءات الذكاء الاصطناعي، معظمها في ${agent}.`)
        : L(`${rate} of AI calls failed.`, `فشل ${rate} من استدعاءات الذكاء الاصطناعي.`);
    }
    case "unpriced": {
      const models = (Array.isArray(p.models) ? p.models : []).map((m) => modelLabel(String(m))).join(", ");
      return L(
        `${models} has no price set, so its cost is not counted. Add a price in Langfuse to complete the picture.`,
        `لا يوجد سعر محدد لـ ${models}، لذا لا تُحتسب تكلفته. أضف سعرًا في Langfuse لاكتمال الصورة.`,
      );
    }
    case "background_share": {
      const feature = p.feature ? featureLabel(str(p.feature), L) : L("Other features", "ميزات أخرى");
      return L(
        `${pct(num(p.share))} of spend happened outside analysis runs, led by ${feature}.`,
        `${pct(num(p.share))} من الإنفاق خارج تشغيلات التحليل، يتصدرها ${feature}.`,
      );
    }
    case "slow_agent":
      return L(
        `${agentLabel(str(p.agent), L)} is the slowest step: some of its AI calls take ${duration(num(p.p95_ms))}.`,
        `${agentLabel(str(p.agent), L)} هو الأبطأ: بعض استدعاءاته تستغرق ${duration(num(p.p95_ms))}.`,
      );
    case "quality_cost": {
      const cost = num(p.cost_pct);
      const costText = cost <= 0
        ? L(`cost per run fell ${Math.abs(Math.round(cost))}%`, `انخفضت تكلفة التشغيل ${Math.abs(Math.round(cost))}%`)
        : L(`cost per run rose ${Math.round(cost)}%`, `ارتفعت تكلفة التشغيل ${Math.round(cost)}%`);
      return L(
        `Quality is ${score(num(p.quality))}/100 (was ${score(num(p.quality_prev))}) while ${costText}.`,
        `الجودة ${score(num(p.quality))}/100 (كانت ${score(num(p.quality_prev))}) بينما ${costText}.`,
      );
    }
    case "quality":
      return L(`Briefs scored ${score(num(p.quality))}/100 on average.`, `حصلت التقارير على ${score(num(p.quality))}/100 في المتوسط.`);
    case "failed_runs":
      return L(
        `${num(p.count)} of ${num(p.total)} runs failed before delivering a brief.`,
        `فشل ${num(p.count)} من ${num(p.total)} تشغيلات قبل تقديم تقرير.`,
      );
    case "runs_change": {
      const up = num(p.pct) > 0;
      const amount = `${Math.abs(Math.round(num(p.pct)))}%`;
      return up
        ? L(`${amount} more analyses than the previous period.`, `تحليلات أكثر بنسبة ${amount} من الفترة السابقة.`)
        : L(`${amount} fewer analyses than the previous period.`, `تحليلات أقل بنسبة ${amount} من الفترة السابقة.`);
    }
    case "no_activity":
      return L("No AI activity in this period yet.", "لا يوجد نشاط للذكاء الاصطناعي في هذه الفترة بعد.");
    default:
      return insight.id;
  }
}

/* ------------------------------------------------------------------ axis helpers */

/** Round a maximum up to a readable axis top: 0.0731 -> 0.08, 1234 -> 1500. */
export function niceMax(value: number): number {
  if (!(value > 0)) return 1;
  const exp = Math.floor(Math.log10(value));
  const base = 10 ** exp;
  const steps = [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10];
  const step = steps.find((s) => value <= s * base) ?? 10;
  return step * base;
}
