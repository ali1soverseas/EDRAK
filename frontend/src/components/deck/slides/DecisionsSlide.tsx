import { useEffect, useState } from "react";
import { useL } from "../../../lib/useL";
import { edrak } from "../../../services/edrak";
import type { BriefOption, BriefV3, DecisionsSlideData } from "../../../types/brief3";
import { Icon } from "../../ui/Icon";
import { AskButton, EvChips } from "../InsightCard";
import { useDeck } from "../context";
import { PlanPanel } from "../PlanPanel";
import { EMPTY_REASON, ReasonPicker, reasonText, type ChoiceReason } from "../DecisionReason";
import { SlideHead } from "./SlideHead";

const CRITERION: Record<string, [string, string]> = {
  speed: ["implementation time", "وقت التنفيذ"],
  cost: ["total cost", "التكلفة الإجمالية"],
  control: ["in-house control", "التحكم الداخلي"],
  quality: ["quality", "الجودة"],
  risk: ["reliability and risk", "الموثوقية والمخاطر"],
  scale: ["scale", "الحجم والنطاق"],
  differentiation: ["differentiation", "التميّز"],
  reversibility: ["reversibility", "إمكانية التراجع"],
  compliance: ["compliance", "الامتثال"],
  revenue: ["revenue", "الإيراد"],
  customer: ["customers", "العملاء"],
  partnership: ["partnership", "الشراكة"],
  talent: ["talent", "الكفاءات"],
};

const RELATION: Record<string, [string, string]> = {
  time_to_value: ["time to value", "الوقت حتى العائد"],
  quality_at_speed: ["quality at speed", "الجودة مع السرعة"],
  timing_risk: ["timing risk", "مخاطر التوقيت"],
  in_house_timeline: ["in-house timeline", "الجدول الزمني للتنفيذ الداخلي"],
  cost_of_failure: ["cost of failure", "تكلفة الفشل"],
  cost_of_ownership: ["cost of ownership", "تكلفة الامتلاك"],
  spend_and_outcome: ["where spend changes the outcome", "أين يغيّر الإنفاق النتيجة"],
  unit_economics: ["unit economics as volume grows", "اقتصاديات الوحدة مع نمو الحجم"],
  who_carries_failure: ["who carries the failure", "من يتحمل الفشل"],
  in_house_quality: ["in-house quality", "جودة التنفيذ الداخلي"],
  reliable_outcome: ["how reliable the customer outcome is", "موثوقية نتيجة العميل"],
  capacity_risk: ["capacity and concentration risk", "مخاطر الطاقة والتركّز"],
  switch_for: ["what a customer would switch for", "ما الذي يدفع العميل للتحوّل"],
  undo_downside: ["how much of the downside can be undone", "ما يمكن التراجع عنه من الخسارة"],
  reversible_cost: ["the cost of a reversible path versus a commitment", "تكلفة المسار القابل للتراجع مقابل الالتزام"],
  regulatory_downside: ["regulatory downside", "المخاطر التنظيمية"],
  compliant_owner: ["who must own the compliant path", "من يملك مسار الامتثال"],
  margin: ["margin", "الهامش"],
  revenue_speed: ["how soon the revenue arrives", "متى يصل الإيراد"],
  revenue_scale: ["how revenue changes as volume grows", "كيف يتغير الإيراد مع نمو الحجم"],
  price_hold: ["whether a distinct offer can hold its price", "قدرة العرض المتميّز على الحفاظ على سعره"],
  keep_customers: ["whether the experience keeps customers", "هل التجربة تحافظ على العملاء"],
  lose_customers: ["the risk of losing customers", "مخاطر خسارة العملاء"],
  customers_wait: ["whether customers will wait", "هل ينتظر العملاء"],
  switch_and_stay: ["what would make a customer switch and stay", "ما الذي يجعل العميل يتحوّل ويبقى"],
  partner_control: ["what ownership is given up to a partner", "ما يُتنازل عنه من الملكية للشريك"],
  partner_speed: ["whether a partner reaches the market sooner", "هل يصل الشريك إلى السوق أسرع"],
  partner_cost: ["the cost of the partner path", "تكلفة مسار الشراكة"],
  partner_compliance: ["whether the partner can carry the regulatory burden", "هل يستطيع الشريك تحمّل العبء التنظيمي"],
  talent_control: ["whether the people exist to own it", "هل تتوفر الكفاءات لامتلاكه"],
  talent_speed: ["whether hiring can still hit the date", "هل يمكن للتوظيف أن يلحق بالموعد"],
  talent_quality: ["whether the team can hold the quality bar", "هل يستطيع الفريق الحفاظ على الجودة"],
  talent_scale: ["whether the team can support the volume", "هل يستطيع الفريق تحمّل الحجم"],
};

function joinLabels(labels: string[], arabic: boolean): string {
  if (labels.length <= 1) return labels[0] ?? "";
  if (labels.length === 2) return arabic ? `${labels[0]} و${labels[1]}` : `${labels[0]} and ${labels[1]}`;
  const head = labels.slice(0, -1).join(arabic ? "، " : ", ");
  return arabic ? `${head}، و${labels[labels.length - 1]}` : `${head}, and ${labels[labels.length - 1]}`;
}

/** Earlier decisions named in the note; the rest are counted. Matches NOTE_TITLES in personalization.py. */
const NOTE_TITLES = 3;

function EmphasisNote({ personalization }: { personalization: NonNullable<DecisionsSlideData["personalization"]> }) {
  const L = useL();
  const names = (personalization.decisions ?? []).map((d) => d.title).filter(Boolean);
  const extra = names.length - NOTE_TITLES;
  const shown = names.slice(0, NOTE_TITLES).join(", ");
  const titlesEn = extra > 0 ? `${shown} and ${extra} more` : shown;
  const titlesAr = extra > 0 ? `${shown} و${extra} أخرى` : shown;
  const basisEn = titlesEn ? `, based on earlier decisions: ${titlesEn}` : "";
  const basisAr = titlesAr ? ` بناءً على قرارات سابقة: ${titlesAr}` : "";
  const ids = (personalization.criteria ?? []).filter((id) => CRITERION[id]);
  const named = ids.length ? ids : personalization.criterion && CRITERION[personalization.criterion] ? [personalization.criterion] : [];
  const legacy = personalization.relation ? RELATION[personalization.relation] : undefined;
  const focusEn = named.length ? joinLabels(named.map((id) => CRITERION[id][0]), false) : legacy?.[0] ?? "";
  const focusAr = named.length ? joinLabels(named.map((id) => CRITERION[id][1]), true) : legacy?.[1] ?? "";
  if (!focusEn) return null;
  const text = L(
    `This analysis looks more closely at ${focusEn}${basisEn}.`,
    `يتعمق هذا التحليل في ${focusAr}${basisAr}.`,
  );
  return <p className="s13 t2 choose-hint"><Icon name="info" size={13} /> {text}</p>;
}

/** The option's title row: its letter, title and the ask button. */
function OptionHead({ o }: { o: BriefOption }) {
  const L = useL();
  const { ask } = useDeck();
  return (
    <div className="row g10">
      <span className="option-key">{o.key}</span>
      <span className="b6 grow" dir="auto" style={{ fontSize: 17 }}>{o.title}</span>
      <AskButton label={L("Ask about this option", "اسأل عن هذا الخيار")} onAsk={() => ask({ title: `${L("Option", "الخيار")} ${o.key}: ${o.title}` })} />
    </div>
  );
}

/** The option's content: thesis, trade-offs, opportunities, risks and what would change it. */
function OptionDetails({ o }: { o: BriefOption }) {
  const L = useL();
  return (
    <>
      <p className="t2 lh14 opt-thesis" dir="auto">{o.thesis || o.description}</p>
      {o.trade_offs?.length > 0 && (
        <div className="opt-sec"><span className="t3 s13">{L("Trade-offs", "المفاضلات")}</span>
          <ul className="plain-list">{o.trade_offs.slice(0, 3).map((x) => <li key={x} className="s13 lh14" dir="auto">{x}</li>)}</ul></div>
      )}
      <div className="opt-two">
        <div className="opt-sec"><span className="t3 s13">{L("Opportunities", "الفرص")}</span>
          {(o.opportunities ?? []).slice(0, 3).map((x) => <span key={x.text} className="s13 lh14 opp" dir="auto"><Icon name="plus" size={11} /> {x.text}</span>)}</div>
        <div className="opt-sec"><span className="t3 s13">{L("Risks", "المخاطر")}</span>
          {(o.risks ?? []).slice(0, 3).map((x) => <span key={x.text} className="s13 lh14 risk" dir="auto"><Icon name="warning" size={11} /> {x.text}</span>)}</div>
      </div>
      {o.would_change_if && <div className="opt-sec"><span className="t3 s13">{L("Would change if", "يتغير إذا")}</span><span className="s13 lh14" dir="auto">{o.would_change_if}</span></div>}
    </>
  );
}

function OptionCard({ o, chosen, onChoose }: { o: BriefOption; chosen: boolean; onChoose: () => void }) {
  const L = useL();
  return (
    <article className={`card col option opt5 ${chosen ? "chosen" : ""}`}>
      <OptionHead o={o} />
      <OptionDetails o={o} />
      <div className="row g8 opt-foot">
        <EvChips refs={o.evidence_refs ?? []} max={4} />
        <span className="grow" />
        <button type="button" className={`btn sm ${chosen ? "ink" : ""}`} onClick={onChoose} aria-pressed={chosen}>
          {chosen ? <><Icon name="check" size={13} /> {L("Chosen", "مختار")}</> : L("Choose this option", "اختر هذا الخيار")}
        </button>
      </div>
    </article>
  );
}

/** What was decided: the chosen option in full, the reason as recorded, who and when. */
function DecisionSummary({ decision, option }: { decision: NonNullable<BriefV3["decision"]>; option?: BriefOption }) {
  const L = useL();
  const when = new Date(decision.recorded_at);
  const date = Number.isNaN(when.getTime()) ? decision.recorded_at : when.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
  return (
    <section className="card col option opt5 decision-summary" style={{ borderInlineStart: "3px solid var(--ink)" }} aria-label={L("Decision recorded", "القرار المسجّل")}>
      <div className="row g8 wrap">
        <span className="chip c-dec"><Icon name="lock" size={12} /> {L("Decision recorded", "سُجّل القرار")}</span>
        <span className="s13 t3">{date}{decision.recorded_by_name ? ` · ${decision.recorded_by_name}` : ""}</span>
      </div>
      {option ? <OptionHead o={option} /> : (
        <div className="row g10">
          <span className="option-key">{decision.option_label}</span>
          <b className="grow" dir="auto" style={{ fontSize: 17 }}>{decision.title}</b>
        </div>
      )}
      <div className="opt-sec">
        <span className="t3 s13">{L("Why it was chosen", "سبب الاختيار")}</span>
        {decision.reason_given && decision.rationale
          ? <span className="s14 lh14" dir="auto">{decision.rationale}</span>
          : <span className="s13 t3">{L("No reason was given.", "لم يُذكر سبب.")}</span>}
      </div>
      {option && <OptionDetails o={option} />}
      <div className="row g8 opt-foot">
        {option && <EvChips refs={option.evidence_refs ?? []} max={4} />}
        <span className="grow" />
        {decision.review_on && <span className="s12 t3">{L("Review on", "المراجعة في")} {decision.review_on}</span>}
      </div>
    </section>
  );
}

/** 04 Decisions: distinct options, not ranked. Choosing one drafts its action plan right here. */
export function DecisionsSlide({ slide }: { slide: DecisionsSlideData }) {
  const L = useL();
  const { brief, reload } = useDeck();
  const options = slide.options.map((k) => brief.options.find((o) => o.key === k)).filter(Boolean) as BriefOption[];
  const [chosen, setChosen] = useState<string | null>(null);
  // The reason typed for each option, kept for this browser tab so a reload does not lose it.
  const storeKey = `edrak.choice-reason.${brief.brief_id}`;
  const [reasons, setReasons] = useState<Record<string, ChoiceReason>>(() => {
    try { return JSON.parse(sessionStorage.getItem(storeKey) ?? "{}") as Record<string, ChoiceReason>; } catch { return {}; }
  });
  const setReason = (key: string, next: ChoiceReason) => setReasons((all) => {
    const updated = { ...all, [key]: next };
    try { sessionStorage.setItem(storeKey, JSON.stringify(updated)); } catch { /* storage full or blocked */ }
    return updated;
  });

  // A recorded decision decides which option is shown as chosen; without one, a plan in progress does.
  const decided = brief.decision ?? null;
  useEffect(() => {
    if (decided) { setChosen(decided.option_label); return; }
    void edrak.actionPlans(brief.brief_id).then((all) => {
      const live = all.find((p) => p.status === "approved") ?? all.find((p) => p.status !== "superseded");
      if (live) setChosen((c) => c ?? live.option_key);
    }).catch(() => undefined);
  }, [brief.brief_id, decided]);

  // Choosing stays on this card: the reason box opens under the options.
  const choose = (key: string) => setChosen(key);
  const option = options.find((o) => o.key === chosen);
  const reason = option ? reasons[option.key] ?? EMPTY_REASON : EMPTY_REASON;
  const [recording, setRecording] = useState(false);
  const [recordError, setRecordError] = useState<string | null>(null);

  // Recording the decision needs only the option; the reason is asked for, the plan is optional.
  const record = async () => {
    if (!option) return;
    setRecording(true); setRecordError(null);
    try {
      const why = reasonText(reason);
      await edrak.recordDecision(brief.brief_id, { option_label: option.key, title: option.title, rationale: why || null });
      try { sessionStorage.removeItem(storeKey); } catch { /* ignore */ }
      reload();
    } catch (e) {
      setRecordError((e as Error).message);
    } finally { setRecording(false); }
  };

  return (
    <div className="slide">
      <SlideHead no={4} name={L("Decisions", "القرارات")}
        title={decided ? L(`Option ${decided.option_label} was chosen`, `اختير الخيار ${decided.option_label}`)
          : options.length ? L(`${options.length} ways forward, not ranked`, `${options.length} طرق للمضي، غير مرتبة`) : L("No options were drafted", "لم تُكتب خيارات")}
        sub={slide.framing}
        aside={<span className="chip c-line"><Icon name="lock" size={12} /> {brief.lifecycle === "decided" ? L("Decision recorded", "سُجّل القرار") : L("The decision stays with you.", "القرار لك.")}</span>} />
      <div className="slide-body">
        {slide.personalization && <EmphasisNote personalization={slide.personalization} />}
        {decided ? null : options.length === 0 ? (
          <div className="empty">{L("The analysis did not produce distinct options. The findings and gaps are the basis for a decision.", "لم ينتج التحليل خيارات مميزة. النتائج والفجوات هي أساس القرار.")}</div>
        ) : (
          <div className="option-row">{options.map((o) => <OptionCard key={o.key} o={o} chosen={chosen === o.key} onChoose={() => choose(o.key)} />)}</div>
        )}
        {decided && <DecisionSummary decision={decided} option={options.find((o) => o.key === decided.option_label)} />}
        {option && !decided && (
          <div className="stack gap8">
            <ReasonPicker optionKey={option.key} value={reason} onChange={(next) => setReason(option.key, next)} />
            <div className="row g8 wrap" style={{ alignItems: "center" }}>
              <span className="s13 t3 grow">
                {reasonText(reason)
                  ? L("Your reason is recorded with the decision.", "يُسجَّل سببك مع القرار.")
                  : L("No reason given yet. You can record the decision without one.", "لم يُذكر سبب بعد. يمكنك تسجيل القرار من دونه.")}
              </span>
              <button type="button" className="btn pri" disabled={recording} aria-busy={recording} onClick={() => void record()}>
                <Icon name="check" size={14} /> {L(`Record decision: option ${option.key}`, `سجّل القرار: الخيار ${option.key}`)}
              </button>
            </div>
            {recordError && <div className="chip c-bad wrap-chip">{recordError}</div>}
          </div>
        )}
        <div>
          {option ? (
            <PlanPanel key={option.key} option={option} orderedOnly={!slide.priorities_known} />
          ) : options.length > 0 && (
            <p className="s13 t3 choose-hint"><Icon name="info" size={13} /> {L("Choose an option, say why, and record the decision. An action plan for it is optional: ordered recommendations with an owner and a validation step, its risks and its opportunities.", "اختر خيارًا واذكر السبب وسجّل القرار. خطة العمل له اختيارية: توصيات مرتبة بمسؤول وخطوة تحقق، ومخاطره وفرصه.")}</p>
          )}
        </div>
      </div>
    </div>
  );
}
