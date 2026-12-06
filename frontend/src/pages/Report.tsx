import { useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { BriefToolbar } from "../components/brief/BriefToolbar";
import { ReportView } from "../components/ReportView";
import { BriefDeck } from "../components/deck/BriefDeck";
import type { BriefV3 } from "../types/brief3";
import { PageChrome } from "../components/shell/AppShell";
import { Icon } from "../components/ui/Icon";
import { useI18n } from "../i18n";
import { useAsync } from "../lib/hooks";
import { api } from "../services/api";

const briefNumber = (n: number) => String(n).padStart(4, "0");

export function Report() {
  const { t, dir, lang } = useI18n();
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const versionParam = searchParams.get("version");
  const version = versionParam === null ? undefined : Number(versionParam);
  const brief = useAsync(() => api.getBrief(id, version), [id, version, lang]);
  const data = brief.data;
  const container = useRef<HTMLDivElement>(null);
  const [fullscreen, setFullscreen] = useState(false);

  const crumbs = [
    { label: t("nav.analyses"), to: "/analyses" },
    { label: data?.analysis_title ?? "…" },
    { label: data ? t("brief.no", { no: briefNumber(data.brief_no) }) : t("brief.crumb") },
  ];
  // The brief uses the narrow rail and owns its scrolling.
  const chrome = <PageChrome crumbs={crumbs} rail flush title={data ? t("brief.no", { no: briefNumber(data.brief_no) }) : t("brief.crumb")} />;

  if (brief.error) {
    return (
      <>
        {chrome}
        <div style={{ padding: "32px 40px" }}>
          <div className="form-error" role="alert">
            <Icon name="warning" size={16} />
            <span>{t("brief.notFound")}</span>
            <button type="button" className="btn sm" onClick={() => navigate("/")}>
              {t("plan.backToList")}
            </button>
          </div>
        </div>
      </>
    );
  }

  if (!data) {
    return (
      <>
        {chrome}
        <div className="col brief-page" aria-busy="true">
          <div className="shim" style={{ height: 36, width: 320 }} />
          <div className="shim" style={{ flex: 1, borderRadius: 20 }} />
        </div>
      </>
    );
  }

  if ((data as unknown as { document_version?: number }).document_version! >= 3 && (data as unknown as BriefV3).cards) {
    const revision = (data as unknown as BriefV3).revision;
    return <>{chrome}<BriefDeck key={`${data.brief_id}:${revision?.version ?? 1}`} initial={data as unknown as BriefV3} /></>;
  }

  return (
    <>
      {chrome}
      <div ref={container} className={`col ${fullscreen ? "brief-fullscreen" : ""}`} style={{ height: "100%", minHeight: 0 }} dir={dir}>
        <BriefToolbar brief={data as never} container={container} fullscreen={fullscreen} setFullscreen={setFullscreen} />
        <div style={{ flex: 1, minHeight: 0, display: "flex", flexDirection: "column" }}>
          <ReportView brief={data} />
        </div>
      </div>
    </>
  );
}
