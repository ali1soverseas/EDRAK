import { describe, expect, it } from "vitest";
import { compact, deltaTone, duration, formatKpi, insightText, money, niceMax, score, signedPct } from "./usage";

const en = (e: string) => e;
const ar = (_e: string, a: string) => a;

describe("usage formatting", () => {
  it("never shows an unknown cost as $0", () => {
    expect(money(null)).toBe("—");
    expect(money(0)).toBe("$0");
  });

  it("formats money at every scale and marks estimates", () => {
    expect(money(12.3)).toBe("$12.30");
    expect(money(0.42)).toBe("$0.42");
    expect(money(0.0042)).toBe("$0.0042");
    expect(money(1234)).toBe("$1.2k");
    expect(money(2.5, true)).toBe("≈$2.50");
  });

  it("compacts token counts", () => {
    expect(compact(15_737_678)).toBe("15.7M");
    expect(compact(429_144)).toBe("429k");
    expect(compact(1_500)).toBe("1.5k");
    expect(compact(980)).toBe("980");
  });

  it("formats durations", () => {
    expect(duration(850)).toBe("850ms");
    expect(duration(48_000)).toBe("48s");
    expect(duration(1_054_205)).toBe("17m 34s");
    expect(duration(7_500_000)).toBe("2h 05m");
    expect(duration(null)).toBe("—");
  });

  it("signs deltas and scores out of 100", () => {
    expect(signedPct(12.4)).toBe("+12%");
    expect(signedPct(-8)).toBe("−8%");
    expect(signedPct(null)).toBe("");
    expect(score(0.798)).toBe("80");
  });

  it("rounds axis tops to readable values", () => {
    expect(niceMax(0.0731)).toBeCloseTo(0.08);
    expect(niceMax(1234)).toBe(1500);
    expect(niceMax(0)).toBe(1);
  });
});

describe("usage KPI semantics", () => {
  const kpi = (delta: number | null) => ({ value: 1, previous: 1, delta_pct: delta, estimated: false });

  it("treats rising cost as bad and rising quality as good", () => {
    expect(deltaTone("spend", kpi(20))).toBe("bad");
    expect(deltaTone("spend", kpi(-20))).toBe("good");
    expect(deltaTone("avg_quality", kpi(5))).toBe("good");
    expect(deltaTone("runs", kpi(50))).toBe("flat");
    expect(deltaTone("spend", kpi(null))).toBe("flat");
  });

  it("formats each KPI in its own unit", () => {
    expect(formatKpi("avg_quality", { ...kpi(0), value: 0.81 })).toBe("81/100");
    expect(formatKpi("success_rate", { ...kpi(0), value: 0.907 })).toBe("91%");
    expect(formatKpi("spend", { ...kpi(0), value: null })).toBe("—");
  });
});

describe("usage insights", () => {
  it("writes each insight in plain English and Arabic", () => {
    const top = { id: "top_agent", tone: "neutral" as const, params: { agent: "market", share: 0.41, prev_share: 0.28 } };
    expect(insightText(top, en)).toBe("Market intelligence accounts for 41% of spend (was 28%).");
    expect(insightText(top, ar)).toContain("تحليل السوق");
    const costly = { id: "costly_run", tone: "warning" as const, params: { title: "Gulf payments", multiple: 3.2 } };
    expect(insightText(costly, en)).toBe("“Gulf payments” cost 3.2× a typical run.");
    const unpriced = { id: "unpriced", tone: "warning" as const, params: { models: ["nvidia/nemotron-x"] } };
    expect(insightText(unpriced, en)).toContain("nemotron-x has no price set");
  });

  it("falls back to the id for an insight it does not know", () => {
    expect(insightText({ id: "future_thing", tone: "neutral", params: {} }, en)).toBe("future_thing");
  });
});
