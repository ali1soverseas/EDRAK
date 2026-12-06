/**
 * Hand-drawn SVG charts for the Usage tab. Same conventions as components/dashboard/charts.tsx:
 * one validated hue (PALETTE[0]) per single-series chart, recessive hairline grid, 2px lines,
 * 4px rounded bar ends, >=8px markers with a surface ring, and a hover tooltip on every chart.
 * Identity is carried by row labels, never by colour alone.
 */
import { useEffect, useMemo, useRef, useState, type ReactNode, type RefObject } from "react";
import { PALETTE } from "../dashboard/charts";
import { niceMax } from "../../lib/usage";

const INK = PALETTE[0];

/** The element's width in CSS pixels, so SVG text stays at its real size at any panel width. */
function useWidth(ref: RefObject<HTMLElement | null>, fallback = 720): number {
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const update = () => setWidth(Math.max(240, Math.round(el.clientWidth)));
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, [ref]);
  return width;
}

interface TipState {
  x: number;
  y: number;
  content: ReactNode;
}

function Tooltip({ tip }: { tip: TipState | null }) {
  if (!tip) return null;
  return (
    <div className="u-tip" style={{ left: tip.x, top: tip.y }} role="status">
      {tip.content}
    </div>
  );
}

/* ------------------------------------------------------------------ area / line over time */

export interface TimePoint {
  t: string;
  value: number | null;
}

export function AreaChart({
  points,
  format,
  formatTick,
  label,
  height = 200,
  integer = false,
  emptyText,
}: {
  points: TimePoint[];
  format: (value: number) => string;
  formatTick: (iso: string) => string;
  label: string;
  height?: number;
  /** Counts: ticks on whole numbers. */
  integer?: boolean;
  /** Shown instead of a flat line when every value is zero. */
  emptyText?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<number | null>(null);
  const W = useWidth(ref), H = height, PL = 52, PR = 12, PT = 12, PB = 26;
  const values = points.map((p) => p.value ?? 0);
  const peak = Math.max(0, ...values);
  const top = integer ? Math.max(4, Math.ceil(niceMax(peak) / 4) * 4) : niceMax(peak);
  const n = points.length;
  const X = (i: number) => PL + (n <= 1 ? 0.5 : i / (n - 1)) * (W - PL - PR);
  const Y = (v: number) => PT + (1 - v / top) * (H - PT - PB);
  const line = points.map((p, i) => `${i ? "L" : "M"}${X(i).toFixed(1)},${Y(p.value ?? 0).toFixed(1)}`).join("");
  const area = n ? `${line}L${X(n - 1).toFixed(1)},${Y(0)}L${X(0).toFixed(1)},${Y(0)}Z` : "";
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => f * top);
  const every = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(W / 90))));

  const onMove = (event: React.PointerEvent<SVGSVGElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const i = Math.round(((x - PL) / (W - PL - PR)) * (n - 1));
    setHover(Math.min(n - 1, Math.max(0, i)));
  };

  const tip: TipState | null = useMemo(() => {
    if (hover === null || !points[hover]) return null;
    return {
      x: Math.min(Math.max(X(hover) - 70, 0), W - 150),
      y: 0,
      content: (
        <>
          <b>{format(points[hover].value ?? 0)}</b>
          <span>{formatTick(points[hover].t)}</span>
        </>
      ),
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hover, points, W]);

  if (emptyText && peak === 0) {
    return <div className="u-chart" ref={ref}><div className="empty s13">{emptyText}</div></div>;
  }

  return (
    <div className="u-chart" ref={ref}>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        width={W}
        height={H}
        role="img"
        aria-label={label}
        onPointerMove={onMove}
        onPointerLeave={() => setHover(null)}
      >
        {ticks.map((v) => (
          <g key={v}>
            <line x1={PL} x2={W - PR} y1={Y(v)} y2={Y(v)} className="u-grid" />
            <text x={PL - 8} y={Y(v) + 4} textAnchor="end" className="u-axis">{format(v)}</text>
          </g>
        ))}
        {points.map((p, i) =>
          i % every === 0 || i === n - 1 ? (
            <text key={p.t} x={X(i)} y={H - 8} textAnchor="middle" className="u-axis">{formatTick(p.t)}</text>
          ) : null,
        )}
        <path d={area} fill={INK} opacity={0.1} />
        <path d={line} fill="none" stroke={INK} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
        {hover !== null && points[hover] && (
          <g>
            <line x1={X(hover)} x2={X(hover)} y1={PT} y2={H - PB} className="u-cross" />
            <circle cx={X(hover)} cy={Y(points[hover].value ?? 0)} r={5} fill={INK} stroke="var(--card)" strokeWidth={2} />
          </g>
        )}
      </svg>
      <Tooltip tip={tip} />
    </div>
  );
}

/* ------------------------------------------------------------------ horizontal bars */

export interface BarRow {
  key: string;
  label: string;
  value: number | null;
  display: string;
  note?: string;
  onClick?: () => void;
}

/** Ranked horizontal bars: label, bar, value. Magnitude in one hue; the label carries identity. */
export function BarList({ rows, emptyText }: { rows: BarRow[]; emptyText: string }) {
  const max = Math.max(0, ...rows.map((r) => r.value ?? 0));
  if (!rows.length) return <div className="empty s13">{emptyText}</div>;
  return (
    <div className="u-bars">
      {rows.map((row) => {
        const width = row.value && max > 0 ? Math.max(2, (row.value / max) * 100) : 0;
        const body = (
          <>
            <span className="u-bar-label ellip" dir="auto">{row.label}</span>
            <span className="u-bar-track" aria-hidden="true">
              {row.value === null ? <i className="u-bar-unknown" /> : <i style={{ width: `${width}%`, background: INK }} />}
            </span>
            <span className="u-bar-value num">{row.display}</span>
            {row.note !== undefined && <span className="u-bar-note s12 muted num">{row.note}</span>}
          </>
        );
        return row.onClick ? (
          <button key={row.key} type="button" className="u-bar-row tap-lite" onClick={row.onClick} title={`${row.label}: ${row.display}`}>
            {body}
          </button>
        ) : (
          <div key={row.key} className="u-bar-row" title={`${row.label}: ${row.display}`}>{body}</div>
        );
      })}
    </div>
  );
}

/* ------------------------------------------------------------------ run timeline */

export interface SwimLane {
  key: string;
  label: string;
  summary: string;
  segments: { id: string; start: number; end: number; error: boolean; tip: ReactNode }[];
}

/** One row per agent; each AI call is a block on the shared clock. Gaps are waiting time. */
export function Swimlane({
  lanes,
  span,
  formatTick,
  label,
  onSelect,
}: {
  lanes: SwimLane[];
  span: number;
  formatTick: (ms: number) => string;
  label: string;
  onSelect?: (id: string) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [tip, setTip] = useState<TipState | null>(null);
  const total = Math.max(span, 1);
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => f * total);
  const at = (ms: number) => `${(ms / total) * 100}%`;

  const show = (event: React.MouseEvent | React.FocusEvent, content: ReactNode) => {
    if (!ref.current) return;
    const box = ref.current.getBoundingClientRect();
    const target = (event.currentTarget as HTMLElement).getBoundingClientRect();
    const x = target.left - box.left + target.width / 2 - 90;
    setTip({ x: Math.min(Math.max(x, 0), box.width - 190), y: target.top - box.top - 64, content });
  };

  return (
    <div className="u-swim" ref={ref} role="img" aria-label={label} onMouseLeave={() => setTip(null)}>
      <div className="u-swim-axis">
        <span />
        <div className="u-swim-ticks">
          {ticks.map((ms) => (
            <span key={ms} style={{ insetInlineStart: at(ms) }}>{formatTick(ms)}</span>
          ))}
        </div>
      </div>
      {lanes.map((lane) => (
        <div key={lane.key} className="u-swim-row">
          <div className="u-swim-label">
            <span className="s13 b6 ellip">{lane.label}</span>
            <span className="s12 muted num">{lane.summary}</span>
          </div>
          <div className="u-swim-track">
            {ticks.map((ms) => <i key={ms} className="u-swim-grid" style={{ insetInlineStart: at(ms) }} />)}
            {lane.segments.map((seg) => (
              <button
                key={seg.id}
                type="button"
                className={`u-swim-seg ${seg.error ? "err" : ""}`}
                style={{ insetInlineStart: at(seg.start), width: `max(4px, ${((seg.end - seg.start) / total) * 100}%)` }}
                onMouseEnter={(e) => show(e, seg.tip)}
                onFocus={(e) => show(e, seg.tip)}
                onBlur={() => setTip(null)}
                onClick={() => onSelect?.(seg.id)}
                aria-label={typeof seg.tip === "string" ? seg.tip : lane.label}
              />
            ))}
          </div>
        </div>
      ))}
      <Tooltip tip={tip} />
    </div>
  );
}

/* ------------------------------------------------------------------ scatter */

export interface ScatterPoint {
  key: string;
  x: number;
  y: number;
  tip: ReactNode;
  onClick?: () => void;
}

/** Cost (x) against quality (y): one dot per run. */
export function Scatter({
  points,
  formatX,
  formatY,
  xLabel,
  yLabel,
  label,
}: {
  points: ScatterPoint[];
  formatX: (v: number) => string;
  formatY: (v: number) => string;
  xLabel: string;
  yLabel: string;
  label: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<string | null>(null);
  const W = useWidth(ref), H = 280, PL = 52, PR = 16, PT = 30, PB = 44;
  const xTop = niceMax(Math.max(0, ...points.map((p) => p.x)));
  // Quality axis in clean steps of 0.1 (10 points out of 100), starting just under the lowest run.
  const yMin = Math.max(0, Math.floor((Math.min(1, ...points.map((p) => p.y)) - 0.02) * 10) / 10);
  const X = (v: number) => PL + (v / xTop) * (W - PL - PR);
  const Y = (v: number) => PT + (1 - (v - yMin) / Math.max(1e-9, 1 - yMin)) * (H - PT - PB);
  const xTicks = [0, 0.25, 0.5, 0.75, 1].map((f) => f * xTop);
  const yStep = 1 - yMin > 0.5 ? 0.2 : 0.1;
  const yTicks = Array.from({ length: Math.round((1 - yMin) / yStep) + 1 }, (_, i) => Math.min(1, yMin + i * yStep));
  const active = points.find((p) => p.key === hover);

  let tip: TipState | null = null;
  if (active) {
    tip = { x: Math.min(Math.max(X(active.x) - 90, 0), W - 190), y: Math.max(Y(active.y) - 78, 0), content: active.tip };
  }

  return (
    <div className="u-chart" ref={ref}>
      <svg viewBox={`0 0 ${W} ${H}`} width={W} height={H} role="img" aria-label={label} onPointerLeave={() => setHover(null)}>
        {yTicks.map((v) => (
          <g key={`y${v}`}>
            <line x1={PL} x2={W - PR} y1={Y(v)} y2={Y(v)} className="u-grid" />
            <text x={PL - 8} y={Y(v) + 4} textAnchor="end" className="u-axis">{formatY(v)}</text>
          </g>
        ))}
        {xTicks.map((v) => (
          <text key={`x${v}`} x={X(v)} y={H - 22} textAnchor="middle" className="u-axis">{formatX(v)}</text>
        ))}
        <text x={(W + PL) / 2} y={H - 4} textAnchor="middle" className="u-axis b6">{xLabel}</text>
        <text x={PL - 8} y={12} textAnchor="end" className="u-axis b6">{yLabel}</text>
        {points.map((p) => (
          <circle
            key={p.key}
            cx={X(p.x)}
            cy={Y(p.y)}
            r={hover === p.key ? 7 : 5}
            fill={INK}
            fillOpacity={hover && hover !== p.key ? 0.35 : 0.85}
            stroke="var(--card)"
            strokeWidth={2}
            style={{ cursor: p.onClick ? "pointer" : "default" }}
            onPointerEnter={() => setHover(p.key)}
            onClick={p.onClick}
          />
        ))}
        {/* Bigger invisible hit targets than the marks. */}
        {points.map((p) => (
          <circle key={`hit-${p.key}`} cx={X(p.x)} cy={Y(p.y)} r={12} fill="transparent"
            onPointerEnter={() => setHover(p.key)} onClick={p.onClick} style={{ cursor: p.onClick ? "pointer" : "default" }} />
        ))}
      </svg>
      <Tooltip tip={tip} />
    </div>
  );
}

/* ------------------------------------------------------------------ share bar */

/** One whole split into parts, with a legend underneath (used for "where the cost is known"). */
export function ShareBar({ parts }: { parts: { key: string; label: string; value: number; tone: "ink" | "soft" | "hatch" }[] }) {
  const total = parts.reduce((sum, p) => sum + p.value, 0) || 1;
  return (
    <div className="stack gap8">
      <div className="seg-bar" role="img" aria-label={parts.map((p) => `${p.label} ${p.value}`).join(", ")}>
        {parts.filter((p) => p.value > 0).map((p) => (
          <i key={p.key} className={p.tone === "hatch" ? "hatch" : ""}
            style={{ width: `${(p.value / total) * 100}%`, background: p.tone === "ink" ? INK : p.tone === "soft" ? "var(--blue-line)" : undefined }}
            title={`${p.label}: ${p.value}`} />
        ))}
      </div>
      <div className="row g12 wrap s12">
        {parts.map((p) => (
          <span key={p.key} className="row g4">
            <i className={`dot ${p.tone === "hatch" ? "hatch dot-line" : ""}`}
              style={{ background: p.tone === "ink" ? INK : p.tone === "soft" ? "var(--blue-line)" : undefined }} />
            {p.label} <b className="num">{p.value}</b>
          </span>
        ))}
      </div>
    </div>
  );
}
