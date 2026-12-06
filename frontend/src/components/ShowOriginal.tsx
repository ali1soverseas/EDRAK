import { useState } from "react";
import { useL } from "../lib/useL";

/** A translated quote can be switched back to the words the source used. */
export function ShowOriginal({ original, onToggle }: { original?: string; onToggle: (showing: boolean) => void }) {
  const L = useL();
  const [showing, setShowing] = useState(false);
  if (!original) return null;
  return (
    <button
      type="button"
      className="linklike s12 t3"
      style={{ background: "none", border: 0, padding: 0, cursor: "pointer", textDecoration: "underline" }}
      onClick={() => {
        setShowing(!showing);
        onToggle(!showing);
      }}
    >
      {showing ? L("Show translation", "عرض الترجمة") : L("Show original", "عرض النص الأصلي")}
    </button>
  );
}

/** The quote in the reader's language, with a toggle to the source wording when it was translated. */
export function Quote({ text, original, max, className, quoted }: {
  text: string; original?: string; max?: number; className?: string; quoted?: boolean;
}) {
  const [showOriginal, setShowOriginal] = useState(false);
  const shown = showOriginal && original ? original : text;
  const cut = max && shown.length > max ? `${shown.slice(0, max)}…` : shown;
  return (
    <>
      <span className={className} dir="auto">{quoted ? `“${cut}”` : cut}</span>
      {original && (
        <span style={{ display: "block", marginTop: 4 }}>
          <ShowOriginal original={original} onToggle={setShowOriginal} />
        </span>
      )}
    </>
  );
}
