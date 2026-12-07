import { useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { PageChrome } from "../components/shell/AppShell";
import { AreaChart, BarList, Scatter, ShareBar, type BarRow } from "../components/usage/charts";
import { ConnectBanner, ConnectionPill, InfoTip, InsightList, KpiTile, RunStatus } from "../components/usage/parts";
import { Segmented } from "../components/ui/Controls";
import { Icon } from "../components/ui/Icon";
import { useI18n } from "../i18n";
import { useAsync, usePolled } from "../lib/hooks";
import { useL } from "../lib/useL";
import {
  agentLabel,
  compact,
  duration,
  featureLabel,
  isCountMetric,
  metricLabel,
  modelLabel,
  money,
  pct,
  score,
  useCaseLabel,
  type Lx,
} from "../lib/usage";
import { edrak } from "../services/edrak";
import type { BreakdownRow, UsageOverview, UsageRange } from "../types/usage";

type Tab = "overview" | "runs" | "breakdown" | "quality";
type Dim = "agent" | "model" | "feature" | "prompt";
const RANGES: UsageRange[] = ["24h", "7d", "30d", "90d"];
const TOP_N = 6;

function dimLabel(dim: Dim, key: string, L: Lx): string {
  if (dim === "agent") return agentLabel(key, L);
  if (dim === "feature") return featureLabel(key, L);
  if (dim === "model") return modelLabel(key);
  return key;
}

/** Top rows by cost, the rest folded into one "Others" row (never a generated extra hue). */
function topRows(rows: BreakdownRow[], dim: Dim, L: Lx, onClick?: (key: string) => void): BarRow[] {
  const head = rows.slice(0, TOP_N);
  const tail = rows.slice(TOP_N);
  const out: BarRow[] = head.map((r) => ({
    key: r.key,
    label: dimLabel(dim, r.key, L),
    value: r.cost,
    display: money(r.cost, r.cost_estimated),
    note: r.share !== null ? pct(r.share) : `${compact(r.calls)} ${L("calls", "استدعاء")}`,
    onClick: onClick ? () => onClick(r.key) : undefined,
  }));
  if (tail.length) {
    const cost = tail.reduce((sum, r) => sum + (r.cost ?? 0), 0);
    const share = tail.reduce((sum, r) => sum + (r.share ?? 0), 0);
    out.push({ key: "__others", label: L(`Others (${tail.length})`, `أخرى (${tail.length})`), value: cost, display: money(cost), note: pct(share) });
  }
  return out;
}

export function Usage() {
  const L = useL();
  const [params, setParams] = useSearchParams();
  const range = (RANGES.includes(params.get("range") as UsageRange) ? params.get("range") : "7d") as UsageRange;
  const tab = (["overview", "runs", "breakdown", "quality"].includes(params.get("tab") ?? "") ? params.get("tab") : "overview") as Tab;
  const set = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    next.set(key, value);
    if (key === "range") next.delete("page");
    setParams(next, { replace: true });
  };

  const overview = usePolled(() => edrak.usageOverview(range), [range], { intervalMs: 60_000 });
  const data = overview.data;

  return (
    <div className="stack gap16 u-page">
      <PageChrome crumbs={[{ label: L("Usage", "الاستخدام") }]} title={L("Usage", "الاستخدام")} />

      <div className="row" style={{ justifyContent: "space-between", alignItems: "flex-end", flexWrap: "wrap", gap: 12 }}>
        <div>
          <div className="eyebrow">{L("AI usage and cost", "استخدام الذكاء الاصطناعي وتكلفته")}</div>
          <h1 style={{ margin: "6px 0 4px" }}>{L("Usage", "الاستخدام")}</h1>
          <div className="s13 muted">
            {L(
              "What your analyses cost, how fast and reliable the agents are, and whether the briefs were worth it.",
              "تكلفة تحليلاتك، وسرعة الوكلاء وموثوقيتهم، وهل كانت التقارير تستحق.",
            )}
          </div>
        </div>
        <div className="row g8 wrap">
          {data && <ConnectionPill connection={data.connection} />}
          {data?.connection.langfuse_url && !data.connection.demo && (
            <a className="btn ghost sm" href={data.connection.langfuse_url} target="_blank" rel="noreferrer">
              {L("Open Langfuse", "فتح Langfuse")} <Icon name="external" size={14} />
            </a>
          )}
          <Segmented
            label={L("Time range", "الفترة")}
            value={range}
            onChange={(v) => set("range", v)}
            options={[
              { value: "24h", label: L("24h", "24 ساعة") },
              { value: "7d", label: L("7 days", "7 أيام") },
              { value: "30d", label: L("30 days", "30 يومًا") },
              { value: "90d", label: L("90 days", "90 يومًا") },
            ]}
          />
        </div>
      </div>

      <div className="u-tabs">
      <Segmented
        label={L("Section", "القسم")}
        value={tab}
        onChange={(v) => set("tab", v)}
        options={[
          { value: "overview", label: L("Overview", "نظرة عامة") },
          { value: "runs", label: L("Runs", "التشغيلات") },
          { value: "breakdown", label: L("Agents & models", "الوكلاء والنماذج") },
          { value: "quality", label: L("Quality", "الجودة") },
        ]}
      />
      </div>

      {data && <ConnectBanner connection={data.connection} />}

      {overview.error && !data ? (
        <div className="empty">{L("Usage could not be loaded. Try again in a moment.", "تعذر تحميل الاستخدام. حاول بعد قليل.")}</div>
      ) : !data ? (
        <Skeleton />
      ) : tab === "overview" ? (
        <OverviewTab data={data} onTab={(t) => set("tab", t)} range={range} />
      ) : tab === "runs" ? (
        <RunsTab range={range} />
      ) : tab === "breakdown" ? (
        <BreakdownTab data={data} />
      ) : (
        <QualityTab data={data} />
      )}

      {data?.truncated && (
        <div className="s12 muted">
          {L("Only the most recent 5,000 AI calls are counted for this range.", "تُحتسب أحدث 5,000 استدعاء فقط لهذه الفترة.")}
        </div>
      )}
    </div>
  );
}

function Skeleton() {
  return (
    <div className="stack gap16" aria-busy="true">
      <div className="kpi-strip">{Array.from({ length: 8 }, (_, i) => <div key={i} className="kpi-tile shim" style={{ height: 92 }} />)}</div>
      <div className="panel shim" style={{ height: 260 }} />
    </div>
  );
}

/* ------------------------------------------------------------------ overview */

function useTick(bucket: "hour" | "day") {
  const { locale } = useI18n();
  return useMemo(() => {
    const fmt = new Intl.DateTimeFormat(locale, bucket === "hour" ? { hour: "2-digit", minute: "2-digit" } : { day: "numeric", month: "short" });
    return (iso: string) => fmt.format(new Date(iso));
  }, [locale, bucket]);
}

function OverviewTab({ data, onTab, range }: { data: UsageOverview; onTab: (t: Tab) => void; range: UsageRange }) {
  const L = useL();
  const navigate = useNavigate();
  const live = data.connection.state === "connected" || data.connection.state === "demo";
  const k = data.kpis;
  // Start on spend, unless nothing is priced yet (spend unknown): an empty spend chart would read
  // as "no activity" while there were calls, so tokens are shown first then.
  const [metric, setMetric] = useState<"cost" | "tokens" | "runs" | "calls">(live ? (k.spend.value ? "cost" : "tokens") : "runs");
  const [dim, setDim] = useState<Dim>("agent");
  const tick = useTick(data.bucket);
  const shown = live ? metric : "runs";
  const points = data.series.map((p) => ({ t: p.t, value: shown === "cost" ? p.cost : shown === "tokens" ? p.tokens : shown === "calls" ? p.calls : p.runs }));
  const format = shown === "cost" ? (v: number) => money(v) : (v: number) => compact(v);
  const cov = data.cost_coverage;

  return (
    <div className="stack gap16">
      <div className="kpi-strip">
        <KpiTile label={L("AI spend", "إنفاق الذكاء الاصطناعي")} kpiKey="spend" kpi={k.spend} waiting={!live} />
        <KpiTile label={L("Cost per run", "تكلفة التشغيل")} kpiKey="cost_per_run" kpi={k.cost_per_run} waiting={!live} />
        <KpiTile label={L("Runs", "التشغيلات")} kpiKey="runs" kpi={k.runs} />
        <KpiTile label={L("Delivered", "تم التسليم")} kpiKey="success_rate" kpi={k.success_rate} />
        <KpiTile label={L("Brief quality", "جودة التقرير")} kpiKey="avg_quality" kpi={k.avg_quality} />
        <KpiTile label={L("Time per run", "مدة التشغيل")} kpiKey="avg_duration_ms" kpi={k.avg_duration_ms} />
        <KpiTile label={L("Tokens", "الرموز")} kpiKey="tokens" kpi={k.tokens} waiting={!live} />
        <KpiTile label={L("Failed AI calls", "استدعاءات فاشلة")} kpiKey="error_rate" kpi={k.error_rate} waiting={!live} />
      </div>

      <InsightList insights={data.insights} />

      <div className="panel stack gap12">
        <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
          <div className="blkh-u">
            <h3>{L("Over time", "عبر الزمن")}</h3>
            <span className="s12 muted">{data.bucket === "hour" ? L("Per hour", "لكل ساعة") : L("Per day", "لكل يوم")}</span>
          </div>
          {live && (
            <Segmented
              label={L("Measure", "المقياس")}
              value={metric}
              onChange={setMetric}
              options={[
                { value: "cost", label: L("Spend", "الإنفاق") },
                { value: "tokens", label: L("Tokens", "الرموز") },
                { value: "calls", label: L("AI calls", "الاستدعاءات") },
                { value: "runs", label: L("Runs", "التشغيلات") },
              ]}
            />
          )}
        </div>
        <AreaChart
          points={points}
          format={format}
          formatTick={tick}
          integer={shown !== "cost"}
          label={L("Usage over time", "الاستخدام عبر الزمن")}
          emptyText={L("Nothing in this period yet.", "لا شيء في هذه الفترة بعد.")}
        />
      </div>

      <div className="u-grid2">
        <div className="panel stack gap12">
          <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
            <div className="blkh-u">
              <h3>{L("Where the money goes", "أين يذهب الإنفاق")}</h3>
              <span className="s12 muted">{L("Share of AI spend", "حصة من إنفاق الذكاء الاصطناعي")}</span>
            </div>
            <Segmented
              label={L("Group by", "التجميع حسب")}
              value={dim}
              onChange={setDim}
              options={[
                { value: "agent", label: L("Agent", "الوكيل") },
                { value: "model", label: L("Model", "النموذج") },
                { value: "feature", label: L("Feature", "الميزة") },
              ]}
            />
          </div>
          {live ? (
            <BarList rows={topRows(data.breakdown[dim], dim, L)} emptyText={L("No AI calls in this period.", "لا استدعاءات في هذه الفترة.")} />
          ) : (
            <div className="empty s13">{L("Appears once Langfuse is connected.", "يظهر بعد ربط Langfuse.")}</div>
          )}
          {live && (
            <button type="button" className="btn ghost sm" style={{ alignSelf: "flex-start" }} onClick={() => onTab("breakdown")}>
              {L("Speed and errors per agent", "السرعة والأخطاء لكل وكيل")} <Icon name="arrow" size={14} />
            </button>
          )}
        </div>

        <div className="panel stack gap12">
          <div className="blkh-u">
            <h3>{L("Most expensive runs", "أعلى التشغيلات تكلفة")}</h3>
            <span className="s12 muted">{L("Click a run to see who worked when", "اضغط على تشغيل لترى من عمل ومتى")}</span>
          </div>
          <TopRuns range={range} live={live} onOpen={(id) => navigate(`/usage/runs/${id}`)} />
          <button type="button" className="btn ghost sm" style={{ alignSelf: "flex-start" }} onClick={() => onTab("runs")}>
            {L("All runs", "كل التشغيلات")} <Icon name="arrow" size={14} />
          </button>
        </div>
      </div>

      {live && cov.langfuse + cov.estimated + cov.unknown > 0 && (
        <div className="panel stack gap8">
          <div className="row g8">
            <h3 style={{ margin: 0 }}>{L("How the cost is known", "كيف تُعرف التكلفة")}</h3>
            <InfoTip text={L(
              "Priced by Langfuse uses the model prices set in Langfuse. Estimated uses EDRAK's price list from token counts. Unpriced calls are not counted in spend.",
              "التسعير من Langfuse يستخدم أسعار النماذج فيه. التقديري يستخدم قائمة أسعار إدراك من عدد الرموز. الاستدعاءات غير المسعّرة لا تُحتسب.",
            )} />
          </div>
          <ShareBar parts={[
            { key: "lf", label: L("Priced by Langfuse", "مسعّر من Langfuse"), value: cov.langfuse, tone: "ink" },
            { key: "est", label: L("Estimated", "تقديري"), value: cov.estimated, tone: "soft" },
            { key: "unk", label: L("Unpriced", "غير مسعّر"), value: cov.unknown, tone: "hatch" },
          ]} />
          {cov.unpriced_models.length > 0 && (
            <div className="s12 muted">{L("No price for", "لا سعر لـ")}: {cov.unpriced_models.map(modelLabel).join(", ")}</div>
          )}
        </div>
      )}
    </div>
  );
}

function TopRuns({ range, live, onOpen }: { range: UsageRange; live: boolean; onOpen: (id: string) => void }) {
  const L = useL();
  const runs = useAsync(() => edrak.usageRuns(range, { sort: live ? "cost" : "started" }), [range, live]);
  if (runs.loading && !runs.data) return <div className="skel-row shim" />;
  const rows = (runs.data?.rows ?? []).slice(0, 5);
  if (!rows.length) return <div className="empty s13">{L("No runs in this period.", "لا تشغيلات في هذه الفترة.")}</div>;
  return (
    <div className="stack">
      {rows.map((r) => (
        <button key={r.request_id} type="button" className="list-row u-row-btn" onClick={() => onOpen(r.request_id)}>
          <div className="grow stack" style={{ minWidth: 0, textAlign: "start" }}>
            <span className="s13 b6 ellip" dir="auto">{r.title}</span>
            <span className="s12 muted">{useCaseLabel(r.use_case, L)} · {duration(r.duration_ms)}</span>
          </div>
          <b className="num s13">{live ? money(r.cost, r.cost_estimated) : score(r.quality)}</b>
        </button>
      ))}
    </div>
  );
}

/* ------------------------------------------------------------------ runs */

function RunsTab({ range }: { range: UsageRange }) {
  const L = useL();
  const navigate = useNavigate();
  const { formatWhen } = useI18n();
  const [sort, setSort] = useState("started");
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const runs = useAsync(() => edrak.usageRuns(range, { sort, status: status || undefined, page }), [range, sort, status, page]);
  const data = runs.data;
  const live = data ? data.connection.state === "connected" || data.connection.state === "demo" : true;
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;

  const head = (key: string, label: string) => (
    <th>
      <button type="button" className={`u-sort ${sort === key ? "on" : ""}`} onClick={() => { setSort(key); setPage(1); }}>
        {label}{sort === key ? " ↓" : ""}
      </button>
    </th>
  );

  return (
    <div className="panel stack gap12">
      <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
        <Segmented
          label={L("Status", "الحالة")}
          value={status}
          onChange={(v) => { setStatus(v); setPage(1); }}
          options={[
            { value: "", label: L("All", "الكل") },
            { value: "completed", label: L("Verified", "متحقق") },
            { value: "partial", label: L("Partial", "جزئي") },
            { value: "failed", label: L("Failed", "فشل") },
          ]}
        />
        {data && <span className="s12 muted">{L(`${data.total} runs`, `${data.total} تشغيل`)}</span>}
      </div>
      {!data ? (
        <div className="stack gap8">{Array.from({ length: 5 }, (_, i) => <div key={i} className="skel-row shim" />)}</div>
      ) : !data.rows.length ? (
        <div className="empty">{L("No runs match.", "لا توجد تشغيلات مطابقة.")}</div>
      ) : (
        <div className="u-table-wrap">
          <table className="tbl u-tbl">
            <thead>
              <tr>
                <th>{L("Analysis", "التحليل")}</th>
                <th>{L("Status", "الحالة")}</th>
                {head("started", L("Started", "البدء"))}
                {head("duration", L("Time", "المدة"))}
                {live && head("cost", L("AI cost", "التكلفة"))}
                {live && head("tokens", L("Tokens", "الرموز"))}
                {live && <th>{L("AI calls", "الاستدعاءات")}</th>}
                {head("quality", L("Quality", "الجودة"))}
              </tr>
            </thead>
            <tbody>
              {data.rows.map((r) => (
                <tr key={r.request_id} className="u-click" onClick={() => navigate(`/usage/runs/${r.request_id}`)}>
                  <td>
                    <Link to={`/usage/runs/${r.request_id}`} className="b6 s13" dir="auto" onClick={(e) => e.stopPropagation()}>{r.title}</Link>
                    <div className="s12 muted">{useCaseLabel(r.use_case, L)}{r.launched_by === "monitor" ? ` · ${L("by a monitor", "بواسطة مراقب")}` : ""}</div>
                  </td>
                  <td><RunStatus status={r.status} /></td>
                  <td className="s13 nw">{r.started_at ? formatWhen(r.started_at) : "—"}</td>
                  <td className="num s13 nw">{duration(r.duration_ms)}</td>
                  {live && <td className="num s13 nw b6">{money(r.cost, r.cost_estimated)}</td>}
                  {live && <td className="num s13">{compact(r.tokens)}</td>}
                  {live && (
                    <td className="num s13">
                      {compact(r.llm_calls)}
                      {r.errors ? <span className="u-err-count"> · {r.errors} {L("failed", "فشل")}</span> : null}
                    </td>
                  )}
                  <td className="num s13">{score(r.quality)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {pages > 1 && (
        <div className="row g8" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn ghost sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>{L("Previous", "السابق")}</button>
          <span className="s12 muted">{page} / {pages}</span>
          <button type="button" className="btn ghost sm" disabled={page >= pages} onClick={() => setPage(page + 1)}>{L("Next", "التالي")}</button>
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ breakdown */

function BreakdownTab({ data }: { data: UsageOverview }) {
  const L = useL();
  const [dim, setDim] = useState<Dim>("agent");
  const live = data.connection.state === "connected" || data.connection.state === "demo";
  const rows = data.breakdown[dim];
  if (!live) return <div className="empty">{L("Agent, model and prompt figures appear once Langfuse is connected.", "تظهر أرقام الوكلاء والنماذج بعد ربط Langfuse.")}</div>;
  return (
    <div className="stack gap16">
      <div className="kpi-strip">
        <KpiTile label={L("AI calls", "الاستدعاءات")} kpiKey="llm_calls" kpi={data.kpis.llm_calls} />
        <KpiTile label={L("Slowest 5% of calls", "أبطأ 5% من الاستدعاءات")} kpiKey="p95_latency_ms" kpi={data.kpis.p95_latency_ms} />
        <KpiTile label={L("Failed AI calls", "استدعاءات فاشلة")} kpiKey="error_rate" kpi={data.kpis.error_rate} />
        <KpiTile label={L("Tokens", "الرموز")} kpiKey="tokens" kpi={data.kpis.tokens} />
      </div>
      <div className="panel stack gap12">
        <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
          <Segmented
            label={L("Group by", "التجميع حسب")}
            value={dim}
            onChange={setDim}
            options={[
              { value: "agent", label: L("Agent", "الوكيل") },
              { value: "model", label: L("Model", "النموذج") },
              { value: "feature", label: L("Feature", "الميزة") },
              { value: "prompt", label: L("Prompt version", "نسخة الموجّه") },
            ]}
          />
          <span className="s12 muted">
            {dim === "prompt"
              ? L("Only calls that used a prompt managed in Langfuse.", "فقط الاستدعاءات التي استخدمت موجّهًا مُدارًا في Langfuse.")
              : L("Typical = half of calls are faster; slowest = 95% are faster.", "المعتاد = نصف الاستدعاءات أسرع؛ الأبطأ = 95% أسرع.")}
          </span>
        </div>
        {!rows.length ? (
          <div className="empty s13">{L("Nothing to show for this grouping.", "لا شيء لعرضه لهذا التجميع.")}</div>
        ) : (
          <div className="u-table-wrap">
            <table className="tbl u-tbl">
              <thead>
                <tr>
                  <th>{dim === "agent" ? L("Agent", "الوكيل") : dim === "model" ? L("Model", "النموذج") : dim === "feature" ? L("Feature", "الميزة") : L("Prompt", "الموجّه")}</th>
                  <th>{L("AI cost", "التكلفة")}</th>
                  <th>{L("Share", "الحصة")}</th>
                  <th>{L("Calls", "الاستدعاءات")}</th>
                  <th>{L("Tokens in / out", "الرموز دخول / خروج")}</th>
                  <th>{L("Typical speed", "السرعة المعتادة")}</th>
                  <th>{L("Slowest", "الأبطأ")}</th>
                  <th>{L("Failed", "فشل")}</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.key}>
                    <td className="b6 s13" dir="auto">{dimLabel(dim, r.key, L)}{dim === "model" && r.cost === null ? <span className="chip c-ins" style={{ marginInlineStart: 6 }}>{L("no price", "بلا سعر")}</span> : null}</td>
                    <td className="num s13 b6">{money(r.cost, r.cost_estimated)}</td>
                    <td className="num s13">{pct(r.share)}</td>
                    <td className="num s13">{compact(r.calls)}</td>
                    <td className="num s13 nw">{compact(r.tokens_in)} / {compact(r.tokens_out)}</td>
                    <td className="num s13">{duration(r.p50_ms)}</td>
                    <td className="num s13">{duration(r.p95_ms)}</td>
                    <td className="num s13">{r.errors ? <span className="u-err-count">{r.errors} ({pct(r.errors / r.calls, 1)})</span> : "0"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ quality */

function QualityTab({ data }: { data: UsageOverview }) {
  const L = useL();
  const navigate = useNavigate();
  const { formatDate } = useI18n();
  const tick = useTick(data.bucket);
  const metrics = Object.entries(data.quality.metrics).filter(([key]) => !isCountMetric(key) && key !== "quality_score");
  const scatter = data.quality.points.filter((p) => p.cost !== null);
  if (!data.quality.points.length) {
    return <div className="empty">{L("No scored briefs in this period yet. Each finished run is scored automatically.", "لا تقارير مُقيّمة في هذه الفترة بعد. يُقيَّم كل تشغيل منتهٍ تلقائيًا.")}</div>;
  }
  return (
    <div className="stack gap16">
      <div className="u-grid2">
        <div className="panel stack gap12">
          <div className="blkh-u">
            <h3>{L("What makes up quality", "مكونات الجودة")}</h3>
            <span className="s12 muted">{L("Average across briefs, out of 100", "المتوسط عبر التقارير، من 100")}</span>
          </div>
          <BarList
            rows={metrics.map(([key, value]) => ({ key, label: metricLabel(key, L), value, display: score(value) }))}
            emptyText={L("No scores yet.", "لا تقييمات بعد.")}
          />
        </div>
        <div className="panel stack gap12">
          <div className="blkh-u">
            <h3>{L("Quality over time", "الجودة عبر الزمن")}</h3>
            <span className="s12 muted">{L("Average brief score", "متوسط درجة التقرير")}</span>
          </div>
          <AreaChart
            points={data.quality.series.map((p) => ({ t: p.t, value: p.quality }))}
            format={(v) => score(v)}
            formatTick={tick}
            label={L("Quality over time", "الجودة عبر الزمن")}
            height={180}
          />
        </div>
      </div>
      {scatter.length > 0 && (
        <div className="panel stack gap12">
          <div className="blkh-u">
            <h3>{L("Is spending more buying better briefs?", "هل الإنفاق الأكبر يعني تقارير أفضل؟")}</h3>
            <span className="s12 muted">{L("Each dot is a run. Top-left is the sweet spot: high quality, low cost.", "كل نقطة تشغيل. أعلى اليسار هو الأفضل: جودة عالية وتكلفة منخفضة.")}</span>
          </div>
          <Scatter
            points={scatter.map((p) => ({
              key: p.request_id,
              x: p.cost ?? 0,
              y: p.quality,
              onClick: () => navigate(`/usage/runs/${p.request_id}`),
              tip: (
                <>
                  <b>{score(p.quality)}/100 · {money(p.cost)}</b>
                  <span dir="auto">{p.title}</span>
                  {p.started_at && <span>{formatDate(p.started_at)}</span>}
                </>
              ),
            }))}
            formatX={(v) => money(v)}
            formatY={(v) => score(v)}
            xLabel={L("AI cost per run", "تكلفة التشغيل")}
            yLabel={L("Quality", "الجودة")}
            label={L("Cost against quality per run", "التكلفة مقابل الجودة لكل تشغيل")}
          />
        </div>
      )}
    </div>
  );
}
