/** Building blocks shared by the Usage overview and the run detail. */
import { useState } from "react";
import { Chip, StatusChip } from "../ui/Chip";
import { Icon } from "../ui/Icon";
import { useL } from "../../lib/useL";
import { GLOSSARY, deltaTone, formatKpi, insightText, signedPct, type KpiKey } from "../../lib/usage";
import type { AnalysisStatus } from "../../types/app";
import type { Insight, Kpi, UsageConnection } from "../../types/usage";

/* ------------------------------------------------------------------ KPI tile */

export function KpiTile({
  label,
  kpiKey,
  kpi,
  waiting,
}: {
  label: string;
  kpiKey: KpiKey;
  kpi: Kpi;
  /** True when this number comes from Langfuse and Langfuse is not connected. */
  waiting?: boolean;
}) {
  const L = useL();
  const tone = deltaTone(kpiKey, kpi);
  const help = GLOSSARY[kpiKey];
  return (
    <div className={`kpi-tile u-kpi ${waiting ? "waiting" : ""}`}>
      <div className="row g4" style={{ justifyContent: "space-between" }}>
        <span className="eyebrow">{label}</span>
        {help && <InfoTip text={L(help[0], help[1])} />}
      </div>
      <div className="kpi-value sm num">{waiting ? "—" : formatKpi(kpiKey, kpi)}</div>
      <div className="s12 muted">
        {waiting ? (
          L("Waiting for Langfuse", "بانتظار Langfuse")
        ) : kpi.delta_pct !== null ? (
          <span className={`u-delta ${tone}`}>
            {kpi.delta_pct > 0 ? "▲" : kpi.delta_pct < 0 ? "▼" : "■"} {signedPct(kpi.delta_pct)}{" "}
            <span className="muted">{L("vs previous", "عن السابقة")}</span>
          </span>
        ) : (
          <span>{L("No earlier data", "لا بيانات سابقة")}</span>
        )}
      </div>
    </div>
  );
}

export function InfoTip({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  return (
    <span className="u-info" onMouseEnter={() => setOpen(true)} onMouseLeave={() => setOpen(false)}>
      <button type="button" aria-label={text} onFocus={() => setOpen(true)} onBlur={() => setOpen(false)} onClick={() => setOpen((v) => !v)}>
        <Icon name="info" size={13} />
      </button>
      {open && <span className="u-info-pop" role="tooltip">{text}</span>}
    </span>
  );
}

/* ------------------------------------------------------------------ connection */

export function ConnectionPill({ connection }: { connection: UsageConnection }) {
  const L = useL();
  switch (connection.state) {
    case "demo":
      return <Chip tone="await" icon="sparkle">{L("Demo data", "بيانات تجريبية")}</Chip>;
    case "connected":
      return <Chip tone="ok" icon="activity">{L("Live from Langfuse", "مباشر من Langfuse")}</Chip>;
    case "not_configured":
      return <Chip tone="draft" icon="pause">{L("Waiting for Langfuse", "بانتظار Langfuse")}</Chip>;
    case "auth_failed":
      return <Chip tone="bad" icon="lock">{L("Langfuse keys rejected", "مفاتيح Langfuse مرفوضة")}</Chip>;
    default:
      return <Chip tone="ins" icon="warning">{L("Langfuse unreachable", "تعذر الوصول إلى Langfuse")}</Chip>;
  }
}

/** Shown above the page when cost, token and speed numbers cannot be read. */
export function ConnectBanner({ connection }: { connection: UsageConnection }) {
  const L = useL();
  if (connection.state === "connected" || connection.state === "demo") return null;
  const why: Record<string, [string, string]> = {
    not_configured: [
      "Langfuse is not connected yet. Run counts, durations and quality below come from EDRAK itself; cost, tokens and speed appear once Langfuse is connected.",
      "لم يتم ربط Langfuse بعد. أعداد التشغيلات والمدد والجودة أدناه من إدراك نفسه؛ وتظهر التكلفة والرموز والسرعة بعد الربط.",
    ],
    unreachable: [
      "EDRAK could not reach Langfuse just now. Showing what EDRAK knows on its own; cost and token figures return when Langfuse is back.",
      "تعذر على إدراك الوصول إلى Langfuse الآن. نعرض ما يعرفه إدراك وحده؛ وتعود أرقام التكلفة عند عودته.",
    ],
    auth_failed: [
      "Langfuse rejected EDRAK's keys. Check LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY.",
      "رفض Langfuse مفاتيح إدراك. تحقق من LANGFUSE_PUBLIC_KEY و LANGFUSE_SECRET_KEY.",
    ],
  };
  const [en, ar] = why[connection.state] ?? why.unreachable;
  return (
    <div className="panel u-banner row g12">
      <Icon name="info" size={18} />
      <div className="grow stack gap4">
        <span className="s13">{L(en, ar)}</span>
        <details className="s12 muted">
          <summary>{L("For engineers: how to connect", "للمهندسين: طريقة الربط")}</summary>
          <pre className="u-pre">{`LANGFUSE_ENABLED=true
LANGFUSE_HOST=${connection.host ?? "http://<langfuse-host>:3000"}
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
# optional: link target for "Open in Langfuse" if the browser reaches it on another URL
LANGFUSE_UI_URL=`}</pre>
          {connection.detail && <div>{L("Last error", "آخر خطأ")}: <code>{connection.detail}</code></div>}
        </details>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ insights */

export function InsightList({ insights }: { insights: Insight[] }) {
  const L = useL();
  if (!insights.length) return null;
  return (
    <div className="panel stack gap8">
      <div className="row g8">
        <Icon name="sparkle" size={16} />
        <span className="eyebrow">{L("What stands out", "أبرز الملاحظات")}</span>
      </div>
      <ul className="u-insights">
        {insights.map((insight, i) => (
          <li key={`${insight.id}-${i}`} className={insight.tone}>
            <Icon name={insight.tone === "warning" ? "warning" : insight.tone === "positive" ? "check" : "arrow"} size={14} />
            <span dir="auto">{insightText(insight, L)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/* ------------------------------------------------------------------ run status */

const KNOWN: AnalysisStatus[] = ["draft", "planning", "awaiting_approval", "awaiting_review", "paused", "running", "completed", "partial", "failed", "cancelled"];

export function RunStatus({ status }: { status: string }) {
  const mapped = (status === "queued" ? "running" : status) as AnalysisStatus;
  return KNOWN.includes(mapped) ? <StatusChip status={mapped} /> : <Chip tone="draft">{status}</Chip>;
}
