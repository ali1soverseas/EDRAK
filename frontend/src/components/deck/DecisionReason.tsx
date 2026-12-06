import { useL } from "../../lib/useL";

/**
 * Quick reasons for a choice. The English phrase is what is sent: decision personalization
 * reads it for keywords (DecisionAnalysis/personalization.py), and each phrase names exactly
 * one of its criteria.
 */
const REASONS: Array<{ id: string; phrase: string; ar: string }> = [
  { id: "speed", phrase: "Gets us to market faster", ar: "يوصلنا إلى السوق أسرع" },
  { id: "cost", phrase: "Lower total cost", ar: "تكلفة إجمالية أقل" },
  { id: "risk", phrase: "Lower risk and more proven", ar: "مخاطر أقل وأكثر إثباتًا" },
  { id: "control", phrase: "Keeps control in-house", ar: "يبقي التحكم داخليًا" },
  { id: "quality", phrase: "Better quality for customers", ar: "جودة أفضل للعملاء" },
  { id: "scale", phrase: "More capacity to scale", ar: "قدرة أكبر على التوسع" },
  { id: "differentiation", phrase: "Helps us stand apart from competitors", ar: "يميزنا عن المنافسين" },
  { id: "reversibility", phrase: "Can be piloted and undone if needed", ar: "يمكن تجربته والتراجع عنه" },
  { id: "compliance", phrase: "Meets regulation and privacy rules", ar: "يفي بالأنظمة وقواعد الخصوصية" },
  { id: "revenue", phrase: "Better margin and revenue upside", ar: "هامش وإيراد أفضل" },
  { id: "customer", phrase: "Stronger customer demand and retention", ar: "طلب واحتفاظ أقوى بالعملاء" },
  { id: "partnership", phrase: "Builds on a strong partnership", ar: "يبني على شراكة قوية" },
  { id: "talent", phrase: "Fits the skills we have", ar: "يناسب المهارات المتاحة لدينا" },
];

export interface ChoiceReason {
  picked: string[];
  text: string;
}

export const EMPTY_REASON: ChoiceReason = { picked: [], text: "" };

/** The rationale sent with the decision: the picked phrases, then the typed text. */
export function reasonText(reason: ChoiceReason): string {
  return [...REASONS.filter((r) => reason.picked.includes(r.id)).map((r) => r.phrase), reason.text.trim()]
    .filter(Boolean)
    .join(". ");
}

/** Asks why an option was chosen. Shown in the Decisions card right after the choice. */
export function ReasonPicker({ optionKey, value, onChange }: {
  optionKey: string;
  value: ChoiceReason;
  onChange: (next: ChoiceReason) => void;
}) {
  const L = useL();
  const toggle = (id: string) =>
    onChange({ ...value, picked: value.picked.includes(id) ? value.picked.filter((x) => x !== id) : [...value.picked, id] });
  return (
    <section className="card col choice-reason" style={{ gap: 12, padding: 16 }} aria-label={L("Reason for the choice", "سبب الاختيار")}>
      <div>
        <div className="b6" style={{ fontSize: 15 }}>{L(`Why did you choose option ${optionKey}?`, `لماذا اخترت الخيار ${optionKey}؟`)}</div>
        <p className="t2 s13 lh14" style={{ margin: "4px 0 0" }}>
          {L("Your reason is saved with the decision when you approve the plan. Later analyses of similar questions look more closely at what mattered to you; they never pick an option for you.",
            "يُحفظ سببك مع القرار عند اعتماد الخطة. تتعمق التحليلات اللاحقة لأسئلة مشابهة فيما كان مهمًا لك، ولا تختار خيارًا نيابة عنك.")}
        </p>
      </div>
      <div className="row g8 wrap" role="group" aria-label={L("What mattered most", "ما الأهم")}>
        {REASONS.map((r) => (
          <button key={r.id} type="button" className={`btn sm ${value.picked.includes(r.id) ? "ink" : ""}`}
            aria-pressed={value.picked.includes(r.id)} onClick={() => toggle(r.id)}>
            {L(r.phrase, r.ar)}
          </button>
        ))}
      </div>
      <div>
        <label className="lbl" htmlFor={`choice-reason-${optionKey}`}>{L("In your own words", "بكلماتك")}</label>
        <textarea id={`choice-reason-${optionKey}`} className="inp" rows={2} value={value.text} dir="auto"
          placeholder={L("e.g. we need this live before the Q3 deadline", "مثلًا: نحتاج هذا قبل موعد الربع الثالث")}
          onChange={(e) => onChange({ ...value, text: e.target.value })} />
      </div>
    </section>
  );
}
