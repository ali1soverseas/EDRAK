import { Fragment, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { PageChrome } from "../components/shell/AppShell";
import { BarList, Swimlane } from "../components/usage/charts";
import { ConnectBanner, ConnectionPill, InfoTip, RunStatus } from "../components/usage/parts";
import { Chip } from "../components/ui/Chip";
import { Icon } from "../components/ui/Icon";
import { useI18n } from "../i18n";
import { useAsync } from "../lib/hooks";
import { useL } from "../lib/useL";
import {
  agentLabel,
  compact,
  duration,
  isCountMetric,
  metricLabel,
  modelLabel,
  money,
  pct,
  score,
  useCaseLabel,
} from "../lib/usage";
import { edrak, HttpError } from "../services/edrak";
import type { RunGeneration, UsageRunDetail } from "../types/usage";

export function UsageRun() {
  const { id = "" } = useParams();
  const L = useL();
  const run = useAsync(() => edrak.usageRun(id), [id]);

  const crumbs = [{ label: L("Usage", "الاستخدام"), to: "/usage" }, { label: run.data?.run.title ?? L("Run", "تشغيل") }];
  return (
    <div className="stack gap16 u-page">
      <PageChrome crumbs={crumbs} title={run.data?.run.title ?? L("Run usage", "استخدام التشغيل")} />
      <Link to="/usage?tab=runs" className="s13 row g4 muted" style={{ alignSelf: "flex-start" }}>
        <span className="u-back"><Icon name="arrow" size={14} /></span> {L("All runs", "كل التشغيلات")}
      </Link>
      {run.error ? (
        <div className="empty">
          {run.error instanceof HttpError && run.error.status === 404
            ? L("This run does not exist in your workspace.", "هذا التشغيل غير موجود في مساحة عملك.")
            : L("This run could not be loaded.", "تعذر تحميل هذا التشغيل.")}
        </div>
      ) : !run.data ? (
        <div className="stack gap16" aria-busy="true">
          <div className="panel shim" style={{ height: 90 }} />
          <div className="panel shim" style={{ height: 280 }} />
        </div>
      ) : (
        <Detail data={run.data} />
      )}
    </div>
  );
}

function Detail({ data }: { data: UsageRunDetail }) {
  const L = useL();
  const { formatDateTime } = useI18n();
  const r = data.run;
  const live = data.connection.state === "connected" || data.connection.state === "demo";
  const [open, setOpen] = useState<string | null>(null);
  const failed = data.generations.filter((g) => g.error).length;

  const lanes = useMemo(
    () =>
      data.lanes.map((lane) => ({
        key: lane.agent,
        label: agentLabel(lane.agent, L),
        summary: `${lane.calls} ${L("calls", "استدعاء")} · ${money(lane.cost)}`,
        segments: lane.segments.map((s) => {
          const gen = data.generations.find((g) => g.id === s.id);
          return {
            id: s.id,
            start: s.start_ms,
            end: s.end_ms,
            error: s.error,
            tip: (
              <>
                <b>{duration(s.end_ms - s.start_ms)}{gen ? ` · ${money(gen.cost, gen.cost_source === "estimated")}` : ""}</b>
                <span>{agentLabel(lane.agent, L)}{gen ? ` · ${modelLabel(gen.model)}` : ""}</span>
                {s.error && <span className="u-err-count">{L("Failed", "فشل")}</span>}
              </>
            ),
          };
        }),
      })),
    [data, L],
  );

  return (
    <>
      <div className="row" style={{ justifyContent: "space-between", alignItems: "flex-end", flexWrap: "wrap", gap: 12 }}>
        <div style={{ minWidth: 0 }}>
          <div className="eyebrow">{useCaseLabel(r.use_case, L)}{r.started_at ? ` · ${formatDateTime(r.started_at)}` : ""}</div>
          <h1 style={{ margin: "6px 0 8px" }} dir="auto">{r.title}</h1>
          <div className="row g8 wrap">
            <RunStatus status={r.status} />
            {data.resumed && <Chip tone="line" icon="pause">{L("Paused for your review, then resumed", "توقف لمراجعتك ثم استُؤنف")}</Chip>}
            <ConnectionPill connection={data.connection} />
          </div>
        </div>
        <div className="row g8 wrap">
          {r.brief_id && (
            <Link className="btn ghost sm" to={`/briefs/${r.brief_id}`}>{L("Open brief", "فتح التقرير")} <Icon name="fileLines" size={14} /></Link>
          )}
          {data.langfuse_url && !data.connection.demo && (
            <a className="btn ghost sm" href={data.langfuse_url} target="_blank" rel="noreferrer">
              {L("Open in Langfuse", "فتح في Langfuse")} <Icon name="external" size={14} />
            </a>
          )}
        </div>
      </div>

      <ConnectBanner connection={data.connection} />

      <div className="kpi-strip six">
        <Stat label={L("AI cost", "التكلفة")} value={live ? money(r.cost, r.cost_estimated) : "—"} />
        <Stat label={L("Time", "المدة")} value={duration(r.duration_ms)} hint={L("Review waiting time left out", "دون وقت انتظار المراجعة")} />
        <Stat label={L("Brief quality", "جودة التقرير")} value={r.quality !== null ? `${score(r.quality)}/100` : "—"} />
        <Stat label={L("Tokens", "الرموز")} value={live ? compact(r.tokens) : "—"} />
        <Stat label={L("AI calls", "الاستدعاءات")} value={live ? compact(r.llm_calls) : "—"} hint={failed ? L(`${failed} failed`, `${failed} فشل`) : undefined} />
        <Stat label={L("Sources", "المصادر")} value={String(data.source_count)} />
      </div>

      {live && data.lanes.length > 0 && (
        <div className="panel stack gap12">
          <div className="row g8">
            <div className="blkh-u">
              <h3>{L("Who worked when", "من عمل ومتى")}</h3>
              <span className="s12 muted">{L("Each block is one AI call. Gaps are waiting: tools, searches or your review.", "كل كتلة استدعاء واحد. الفراغات انتظار: أدوات أو بحث أو مراجعتك.")}</span>
            </div>
          </div>
          <Swimlane
            lanes={lanes}
            span={data.span_ms}
            formatTick={(ms) => (ms === 0 ? "0" : duration(ms))}
            label={L("Timeline of AI calls by agent", "الجدول الزمني للاستدعاءات حسب الوكيل")}
            onSelect={(gid) => {
              setOpen(gid);
              document.getElementById(`gen-${gid}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
            }}
          />
        </div>
      )}

      <div className="u-grid2">
        {live && (
          <div className="panel stack gap12">
            <div className="blkh-u">
              <h3>{L("Cost by agent", "التكلفة حسب الوكيل")}</h3>
              <span className="s12 muted">{L("Which part of the analysis cost the most", "أي جزء من التحليل كلّف أكثر")}</span>
            </div>
            <BarList
              rows={data.agents.map((a) => ({
                key: a.key,
                label: agentLabel(a.key, L),
                value: a.cost,
                display: money(a.cost, a.cost_estimated),
                note: a.share !== null ? pct(a.share) : `${a.calls}`,
              }))}
              emptyText={L("No AI calls recorded for this run.", "لا استدعاءات مسجلة لهذا التشغيل.")}
            />
          </div>
        )}
        <div className="panel stack gap12">
          <div className="blkh-u">
            <h3>{L("Quality checks", "فحوصات الجودة")}</h3>
            <span className="s12 muted">{L("Scored automatically when the run finished", "تُقيّم تلقائيًا عند انتهاء التشغيل")}</span>
          </div>
          {data.scores.length ? (
            <BarList
              rows={data.scores
                .filter((s) => !isCountMetric(s.name))
                .map((s) => ({ key: s.name, label: metricLabel(s.name, L), value: s.value, display: score(s.value) }))}
              emptyText=""
            />
          ) : (
            <div className="empty s13">{L("Not scored yet.", "لم يُقيّم بعد.")}</div>
          )}
          {data.scores.filter((s) => isCountMetric(s.name)).map((s) => (
            <div key={s.name} className="row s13" style={{ justifyContent: "space-between" }}>
              <span>{metricLabel(s.name, L)}</span><b className="num">{s.value}</b>
            </div>
          ))}
        </div>
      </div>

      {live && data.generations.length > 0 && (
        <div className="panel stack gap12">
          <div className="row g8">
            <h3 style={{ margin: 0 }}>{L("Every AI call", "كل استدعاء")}</h3>
            <InfoTip text={L("For engineers: model, prompt version, tokens and what was sent and received. Click a row to expand.", "للمهندسين: النموذج ونسخة الموجّه والرموز وما أُرسل واستُقبل. اضغط على صف للتوسيع.")} />
          </div>
          <div className="u-table-wrap">
            <table className="tbl u-tbl tight">
              <thead>
                <tr>
                  <th>{L("At", "عند")}</th>
                  <th>{L("Agent", "الوكيل")}</th>
                  <th>{L("Model", "النموذج")}</th>
                  <th>{L("Tokens in / out", "الرموز دخول / خروج")}</th>
                  <th>{L("Took", "استغرق")}</th>
                  <th>{L("Cost", "التكلفة")}</th>
                </tr>
              </thead>
              <tbody>
                {data.generations.map((g) => (
                  <GenerationRow key={g.id} g={g} open={open === g.id} onToggle={() => setOpen(open === g.id ? null : g.id)} />
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {data.traces.length > 0 && !data.connection.demo && (
        <div className="s12 muted row g8 wrap">
          <span>{L("Langfuse traces", "تتبعات Langfuse")}:</span>
          {data.traces.map((t) => (t.url ? <a key={t.id} href={t.url} target="_blank" rel="noreferrer" className="u-code">{t.id.slice(0, 8)}</a> : <span key={t.id} className="u-code">{t.id.slice(0, 8)}</span>))}
        </div>
      )}
    </>
  );
}

function Stat({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="kpi-tile u-kpi">
      <span className="eyebrow">{label}</span>
      <div className="kpi-value sm num">{value}</div>
      {hint && <div className="s12 muted">{hint}</div>}
    </div>
  );
}

function GenerationRow({ g, open, onToggle }: { g: RunGeneration; open: boolean; onToggle: () => void }) {
  const L = useL();
  return (
    <Fragment>
      <tr id={`gen-${g.id}`} className={`u-click ${open ? "open" : ""} ${g.error ? "u-err-row" : ""}`} onClick={onToggle} aria-expanded={open}>
        <td className="num s13 nw">{duration(g.start_ms)}</td>
        <td className="s13">{agentLabel(g.agent, L)}{g.step ? <span className="muted"> · {g.step}</span> : null}</td>
        <td className="s13 u-code ellip" style={{ maxWidth: 220 }} title={g.model}>{modelLabel(g.model)}</td>
        <td className="num s13 nw">{compact(g.input_tokens)} / {compact(g.output_tokens)}</td>
        <td className="num s13 nw">{duration(g.latency_ms)}</td>
        <td className="num s13 nw">
          {g.cost_source === "unknown" ? <span className="muted">{L("no price", "بلا سعر")}</span> : money(g.cost, g.cost_source === "estimated")}
          {g.error && <span className="u-err-count"> · {L("failed", "فشل")}</span>}
        </td>
      </tr>
      {open && (
        <tr className="u-gen-detail">
          <td colSpan={6}>
            <div className="stack gap8">
              <div className="row g12 wrap s12 muted">
                {g.prompt && <span>{L("Prompt", "الموجّه")}: <code>{g.prompt}</code></span>}
                {g.ttft_ms !== null && <span>{L("First words after", "أول كلمات بعد")} {duration(g.ttft_ms)}</span>}
                <span>{L("Cost source", "مصدر التكلفة")}: {g.cost_source === "langfuse" ? "Langfuse" : g.cost_source === "estimated" ? L("estimated", "تقديري") : L("unpriced", "غير مسعّر")}</span>
              </div>
              {g.status_message && <div className="u-err-count s13">{g.status_message}</div>}
              {g.input_preview && (
                <div><div className="eyebrow">{L("Sent", "المُرسَل")}</div><pre className="u-pre" dir="auto">{g.input_preview}</pre></div>
              )}
              {g.output_preview && (
                <div><div className="eyebrow">{L("Received", "المُستقبَل")}</div><pre className="u-pre" dir="auto">{g.output_preview}</pre></div>
              )}
            </div>
          </td>
        </tr>
      )}
    </Fragment>
  );
}
