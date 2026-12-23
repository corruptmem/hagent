import { useLayoutEffect, useRef, useState, type RefObject } from "react";
import type { OutputWrite } from "../../api/outputs";
import "./valueChart.css";
import { formatDate } from "../../components/dateTime";

/**
 * The values of one numeric output over time (TASK-111): a step line,
 * because an output keeps its value until the next write. Live writes are
 * a solid line with filled dots. Shadow writes are a dashed line with
 * hollow dots, so the two series differ by more than colour. A legend
 * shows when both series have points. The list under the chart is the
 * table view of the same points.
 */

const HEIGHT = 180;
const PAD = { top: 12, right: 12, bottom: 24, left: 48 };
// The least room in px for each dot of a series.
const DOT_SPACE = 14;

interface Point {
  write: OutputWrite;
  t: number;
  v: number;
}

function useWidth(): [RefObject<HTMLDivElement | null>, number] {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(600);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => {
      if (el.clientWidth > 0) setWidth(el.clientWidth);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => {
      observer.disconnect();
    };
  }, []);
  return [ref, width];
}

function points(writes: OutputWrite[], shadow: boolean): Point[] {
  return writes
    .filter((w) => w.shadow === shadow && typeof w.value === "number")
    .map((w) => ({
      write: w,
      t: Date.parse(w.written_at),
      v: w.value as number,
    }))
    .filter((p) => Number.isFinite(p.t))
    .sort((a, b) => a.t - b.t);
}

function short(value: number): string {
  return Math.abs(value) >= 1000 || Number.isInteger(value)
    ? String(Math.round(value * 100) / 100)
    : value.toPrecision(3);
}

export function ValueChart({
  writes,
  unit,
  onOpen,
}: {
  writes: OutputWrite[];
  unit: string | null;
  onOpen: (invocationId: string) => void;
}) {
  const [box, width] = useWidth();
  const [hover, setHover] = useState<Point | null>(null);
  const live = points(writes, false);
  const shadow = points(writes, true);
  const all = [...live, ...shadow];
  if (all.length === 0) return null;

  const plotW = Math.max(40, width - PAD.left - PAD.right);
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  let t0 = Math.min(...all.map((p) => p.t));
  let t1 = Math.max(...all.map((p) => p.t));
  if (t0 === t1) {
    t0 -= 60_000;
    t1 += 60_000;
  }
  let v0 = Math.min(...all.map((p) => p.v));
  let v1 = Math.max(...all.map((p) => p.v));
  if (v0 === v1) {
    v0 -= 1;
    v1 += 1;
  }
  const x = (t: number) => PAD.left + ((t - t0) / (t1 - t0)) * plotW;
  const y = (v: number) => PAD.top + (1 - (v - v0) / (v1 - v0)) * plotH;
  const step = (list: Point[]) =>
    list
      .map((p, i) => {
        const px = x(p.t).toFixed(1);
        const py = y(p.v).toFixed(1);
        return i === 0 ? `M${px},${py}` : `H${px}V${py}`;
      })
      .join("");
  const ticks = [v0, (v0 + v1) / 2, v1];
  const suffix = unit ? ` ${unit}` : "";
  const both = live.length > 0 && shadow.length > 0;
  // A series shows a dot for each point only when the dots have room. The
  // point under the pointer always has a dot.
  const room = (list: Point[]) => list.length * DOT_SPACE <= plotW;
  const dotted = [...(room(live) ? live : []), ...(room(shadow) ? shadow : [])];
  if (hover && !dotted.includes(hover)) dotted.push(hover);

  const nearest = (clientX: number, rect: DOMRect): Point | null => {
    const at = clientX - rect.left;
    let best: Point | null = null;
    for (const p of all) {
      if (!best || Math.abs(x(p.t) - at) < Math.abs(x(best.t) - at)) best = p;
    }
    return best;
  };

  return (
    <div className="value-chart" ref={box}>
      {both ? (
        <div className="value-chart-legend">
          <span className="legend-live">Live</span>
          <span className="legend-shadow">Shadow</span>
        </div>
      ) : null}
      <p className="value-chart-readout" aria-live="polite">
        {hover
          ? `${short(hover.v)}${suffix} · ${formatDate(hover.write.written_at)}${hover.write.shadow ? " · shadow" : ""}`
          : " "}
      </p>
      <svg
        width={width}
        height={HEIGHT}
        role="img"
        aria-label={`Values over time, ${String(all.length)} points`}
        onPointerMove={(e) => {
          setHover(nearest(e.clientX, e.currentTarget.getBoundingClientRect()));
        }}
        onPointerLeave={() => {
          setHover(null);
        }}
        onClick={() => {
          if (hover?.write.invocation_id) onOpen(hover.write.invocation_id);
        }}
      >
        {ticks.map((v) => (
          <g key={v} className="value-chart-grid">
            <line x1={PAD.left} x2={PAD.left + plotW} y1={y(v)} y2={y(v)} />
            <text x={PAD.left - 6} y={y(v)} dy="0.32em" textAnchor="end">
              {short(v)}
            </text>
          </g>
        ))}
        <g className="value-chart-axis">
          <text x={PAD.left} y={HEIGHT - 6} textAnchor="start">
            {formatDate(t0, "dayMonth")} {formatDate(t0, "time")}
          </text>
          <text x={PAD.left + plotW} y={HEIGHT - 6} textAnchor="end">
            {formatDate(t1, "dayMonth")} {formatDate(t1, "time")}
          </text>
        </g>
        {hover ? (
          <line
            className="value-chart-cross"
            x1={x(hover.t)}
            x2={x(hover.t)}
            y1={PAD.top}
            y2={PAD.top + plotH}
          />
        ) : null}
        {live.length ? <path className="series-live" d={step(live)} /> : null}
        {shadow.length ? (
          <path className="series-shadow" d={step(shadow)} />
        ) : null}
        {dotted.map((p) => (
          <circle
            key={`${p.write.shadow ? "s" : "l"}${String(p.write.id)}`}
            className={p.write.shadow ? "dot-shadow" : "dot-live"}
            cx={x(p.t)}
            cy={y(p.v)}
            r={hover === p ? 5 : 4}
          />
        ))}
      </svg>
    </div>
  );
}
