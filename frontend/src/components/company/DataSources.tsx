import { useState } from "react";
import { useAsync } from "../../lib/hooks";
import { useL } from "../../lib/useL";
import { edrak, HttpError, type DataSources as Sources, type SourceTest } from "../../services/edrak";
import { Icon } from "../ui/Icon";

type Kind = "database" | "rest_api";

const errorText = (e: unknown, fallback: string) => (e instanceof HttpError || e instanceof Error ? e.message : fallback);

function Status({ status, L }: { status: string; L: ReturnType<typeof useL> }) {
  if (status === "ok") return <span className="chip c-ok"><Icon name="check" size={12} /> {L("Connected", "متصل")}</span>;
  if (status === "error") return <span className="chip c-ins"><Icon name="warning" size={12} /> {L("Last test failed", "فشل آخر اختبار")}</span>;
  return <span className="chip c-line">{L("Not tested", "لم يُختبر")}</span>;
}

/** The company's own database and REST API, read by the internal worker. Secrets are written, never read back. */
export function DataSourcesCard() {
  const L = useL();
  const data = useAsync(() => edrak.dataSources(), []);
  const [sources, setSources] = useState<Sources | null>(null);
  const [editing, setEditing] = useState<Kind | null>(null);
  const [tests, setTests] = useState<Partial<Record<Kind, SourceTest>>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [password, setPassword] = useState("");
  const [askDemo, setAskDemo] = useState(false);
  const s = sources ?? data.data;

  // Form state: secrets start empty, so leaving them empty keeps what is saved.
  const [uri, setUri] = useState("");
  const [tables, setTables] = useState("");
  const [dbDesc, setDbDesc] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [specUrl, setSpecUrl] = useState("");
  const [headerName, setHeaderName] = useState("Authorization");
  const [headerValue, setHeaderValue] = useState("");
  const [clearAuth, setClearAuth] = useState(false);
  const [apiDesc, setApiDesc] = useState("");

  const open = (kind: Kind) => {
    setError(""); setPassword(""); setAskDemo(false); setEditing(kind);
    if (kind === "database") {
      setUri(""); setTables((s?.database?.allowed_tables ?? []).join(", ")); setDbDesc(s?.database?.description ?? "");
    } else {
      setBaseUrl(s?.rest_api?.base_url ?? ""); setSpecUrl(s?.rest_api?.openapi_spec_url ?? "");
      setHeaderName(s?.rest_api?.header_names?.[0] ?? "Authorization"); setHeaderValue(""); setClearAuth(false);
      setApiDesc(s?.rest_api?.description ?? "");
    }
  };

  const run = async (work: () => Promise<Sources>) => {
    setBusy(true); setError("");
    try {
      setSources(await work());
      setEditing(null); setAskDemo(false); setPassword("");
    } catch (e) {
      setError(errorText(e, L("Could not save.", "تعذر الحفظ.")));
    } finally {
      setBusy(false);
    }
  };

  const save = () => run(() => editing === "database"
    ? edrak.saveDatabase({
        connection_uri: uri.trim() || undefined, password, description: dbDesc,
        allowed_tables: tables.split(",").map((t) => t.trim()).filter(Boolean),
      })
    : edrak.saveRestApi({
        base_url: baseUrl, openapi_spec_url: specUrl.trim() || undefined, description: apiDesc, password, clear_auth: clearAuth,
        auth_headers: !clearAuth && headerValue.trim() ? { [headerName.trim() || "Authorization"]: headerValue.trim() } : undefined,
      }));

  const test = async (kind: Kind) => {
    setBusy(true);
    try {
      const result = await edrak.testDataSource(kind);
      setTests((t) => ({ ...t, [kind]: result }));
      setSources(await edrak.dataSources());
    } catch (e) {
      setTests((t) => ({ ...t, [kind]: { ok: false, message: errorText(e, "Test failed"), details: [] } }));
    } finally {
      setBusy(false);
    }
  };

  const remove = (kind: Kind) => run(() => edrak.removeDataSource(kind));

  if (!s) return <section className="card pad profile-sec wide" aria-busy="true"><div className="shim" style={{ height: 80, borderRadius: 12 }} /></section>;

  const passwordField = (
    <label className="field"><span>{L("Your account password", "كلمة مرور حسابك")}</span>
      <input className="input" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} /></label>
  );

  const card = (kind: Kind, title: string, icon: "layers" | "link") => {
    const src = kind === "database" ? s.database : s.rest_api;
    const t = tests[kind];
    return (
      <div className="card pad stack gap8" style={{ flex: "1 1 320px", minWidth: 0 }}>
        <div className="row jb">
          <b className="row g6"><Icon name={icon} size={15} /> {title}</b>
          {src && <Status status={src.status} L={L} />}
        </div>
        {!src ? <span className="s13 t3">{L("Not connected.", "غير متصل.")}</span> : (
          <div className="stack gap4 s13">
            {kind === "database" && s.database && <>
              <span className="ellip" dir="ltr"><Icon name="lock" size={12} /> {s.database.display ?? "••••"}</span>
              <span className="t3">{s.database.allowed_tables?.length ? `${L("Tables", "الجداول")}: ${s.database.allowed_tables.join(", ")}` : L("All tables", "كل الجداول")}</span>
            </>}
            {kind === "rest_api" && s.rest_api && <>
              <span className="ellip" dir="ltr">{s.rest_api.base_url}</span>
              <span className="t3"><Icon name="lock" size={12} /> {s.rest_api.header_names.length ? `${s.rest_api.header_names.join(", ")}: ••••` : L("No auth headers", "بلا ترويسات مصادقة")}</span>
            </>}
            {src.description && <span className="t2" dir="auto">{src.description}</span>}
            {src.status === "error" && src.last_error && <span className="s12" style={{ color: "var(--ins, #b54708)" }}>{src.last_error}</span>}
          </div>
        )}
        {t && <span className={`s12 ${t.ok ? "" : "t2"}`}>{t.message}{t.details.length > 0 && ` (${t.details.slice(0, 8).join(", ")}${t.details.length > 8 ? "…" : ""})`}</span>}
        <div className="row g8 wrap">
          <button type="button" className="btn sm" disabled={busy || !s.key_configured} onClick={() => open(kind)}><Icon name="pencil" size={13} /> {src ? L("Change", "تغيير") : L("Connect", "اتصال")}</button>
          {src && <button type="button" className="btn ghost sm" disabled={busy} onClick={() => void test(kind)}><Icon name="refresh" size={13} /> {L("Test connection", "اختبار الاتصال")}</button>}
          {src && <button type="button" className="btn ghost sm" disabled={busy} onClick={() => void remove(kind)}><Icon name="trash" size={13} /> {L("Remove", "إزالة")}</button>}
        </div>
      </div>
    );
  };

  return (
    <section className="card pad profile-sec wide" aria-label={L("Data sources", "مصادر البيانات")}>
      <div className="row jb wrap g8">
        <span className="eyebrow">{L("Data sources", "مصادر البيانات")}</span>
        {s.demo_available && <button type="button" className="btn ghost sm" disabled={busy || !s.key_configured} onClick={() => { setEditing(null); setError(""); setPassword(""); setAskDemo(true); }}>
          <Icon name="sparkle" size={13} /> {L("Use the demo sources", "استخدم المصادر التجريبية")}</button>}
      </div>
      <span className="s13 t2">{L("Your own database and API, which the internal researcher reads in every analysis. Addresses and keys are encrypted on the server and are never shown again.",
        "قاعدة بياناتك وواجهتك البرمجية التي يقرؤها الباحث الداخلي في كل تحليل. تُشفَّر العناوين والمفاتيح على الخادم ولا تُعرض مرة أخرى.")}</span>
      {!s.key_configured && <span className="s13" style={{ color: "var(--ins, #b54708)" }}><Icon name="warning" size={13} /> {L("Saving is off: set EDRAK_SECRETS_KEY in the server's .env (see .env.example).", "الحفظ متوقف: اضبط EDRAK_SECRETS_KEY في ملف ‎.env على الخادم (راجع ‎.env.example).")}</span>}

      <div className="row g12 wrap" style={{ alignItems: "stretch" }}>
        {card("database", L("Database", "قاعدة البيانات"), "layers")}
        {card("rest_api", L("REST API", "واجهة REST"), "link")}
      </div>

      {askDemo && (
        <div className="card pad stack gap8">
          <span className="s13 t2">{L("This saves the bundled NVIDIA demo database and API in place of anything saved here. The demo API must be running (start_system.ps1).",
            "يحفظ هذا قاعدة بيانات NVIDIA التجريبية وواجهتها بدلًا من أي مصدر محفوظ. يجب تشغيل الواجهة التجريبية (start_system.ps1).")}</span>
          {passwordField}
          {error && <span className="s13" style={{ color: "var(--bad, #b42318)" }}>{error}</span>}
          <div className="row g8"><button type="button" className="btn pri sm" disabled={busy || !password} onClick={() => void run(() => edrak.useDemoSources(password))}>{L("Save the demo sources", "احفظ المصادر التجريبية")}</button>
            <button type="button" className="btn ghost sm" onClick={() => setAskDemo(false)}>{L("Cancel", "إلغاء")}</button></div>
        </div>
      )}

      {editing && (
        <form className="card pad stack gap10" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <b>{editing === "database" ? L("Database", "قاعدة البيانات") : L("REST API", "واجهة REST")}</b>
          {editing === "database" ? <>
            <label className="field"><span>{L("Address", "العنوان")}</span>
              <input className="input" dir="ltr" autoComplete="off" value={uri} onChange={(e) => setUri(e.target.value)}
                placeholder={s.database?.has_secret ? L("Saved (encrypted). Leave empty to keep it.", "محفوظ (مشفّر). اتركه فارغًا للإبقاء عليه.") : "postgresql://user:password@host:5432/name"} /></label>
            <label className="field"><span>{L("Tables it may read (comma separated, empty for all)", "الجداول المسموح بقراءتها (مفصولة بفواصل، فارغ للكل)")}</span>
              <input className="input" dir="ltr" value={tables} onChange={(e) => setTables(e.target.value)} placeholder="deals, products" /></label>
            <label className="field"><span>{L("What is in it", "ما الذي تحتويه")}</span>
              <input className="input" dir="auto" value={dbDesc} onChange={(e) => setDbDesc(e.target.value)} /></label>
          </> : <>
            <label className="field"><span>{L("Base URL", "العنوان الأساسي")}</span>
              <input className="input" dir="ltr" value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="https://api.example.com" /></label>
            <label className="field"><span>{L("OpenAPI spec URL (empty for <base URL>/openapi.json)", "رابط مواصفة OpenAPI (فارغ لـ ‎/openapi.json)")}</span>
              <input className="input" dir="ltr" value={specUrl} onChange={(e) => setSpecUrl(e.target.value)} /></label>
            <div className="row g8 wrap">
              <label className="field" style={{ flex: "0 1 200px" }}><span>{L("Auth header", "ترويسة المصادقة")}</span>
                <input className="input" dir="ltr" value={headerName} onChange={(e) => setHeaderName(e.target.value)} disabled={clearAuth} /></label>
              <label className="field grow"><span>{L("Value", "القيمة")}</span>
                <input className="input" dir="ltr" type="password" autoComplete="off" value={headerValue} onChange={(e) => setHeaderValue(e.target.value)} disabled={clearAuth}
                  placeholder={s.rest_api?.header_names?.length ? L("Saved (encrypted). Leave empty to keep it.", "محفوظ (مشفّر). اتركه فارغًا للإبقاء عليه.") : "Bearer …"} /></label>
            </div>
            {s.rest_api?.header_names?.length ? <label className="row g6 s13"><input type="checkbox" checked={clearAuth} onChange={(e) => setClearAuth(e.target.checked)} /> {L("Remove the saved auth headers", "أزل ترويسات المصادقة المحفوظة")}</label> : null}
            <label className="field"><span>{L("What it offers", "ما الذي تقدمه")}</span>
              <input className="input" dir="auto" value={apiDesc} onChange={(e) => setApiDesc(e.target.value)} /></label>
          </>}
          {passwordField}
          <span className="s12 t3"><Icon name="shield" size={12} /> {L("Read-only: the researcher runs SELECT queries and GET requests only.", "للقراءة فقط: ينفّذ الباحث استعلامات SELECT وطلبات GET فقط.")}</span>
          {error && <span className="s13" style={{ color: "var(--bad, #b42318)" }}>{error}</span>}
          <div className="row g8">
            <button type="submit" className="btn pri sm" disabled={busy || !password}>{L("Save", "حفظ")}</button>
            <button type="button" className="btn ghost sm" onClick={() => setEditing(null)}>{L("Cancel", "إلغاء")}</button>
          </div>
        </form>
      )}
    </section>
  );
}
