import { useLayoutEffect, useRef, useState, type RefObject } from "react";
import type { ChartPoint } from "./safety";

/**
 * Simple inline SVG line chart for A2UI panels (TASK-270.3).
 *
 * Uses no chart library and only `--hg-*` design tokens. It mirrors the
 * visual style of `ValueChart.tsx`, fits phone widths cleanly with
 * `ResizeObserver`, draws a gap for any missing (`null`) reading, and
 * reports the last real value as `Latest`.
 */

const HEIGHT = 168;
const PAD = { top: 14, right: 12, bottom: 26, left: 42 };
const DOT_SPACE = 24;

function useContainerWidth(): [RefObject<HTMLDivElement | null>, number] {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(320);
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

function formatNum(value: number): string {
  if (Math.abs(value) >= 1000) return String(Math.round(value));
  return Number.isInteger(value) ? String(value) : value.toFixed(1);
}

interface IndexedPoint {
  index: number;
  label: string;
  value: number;
}

/** Split points into contiguous non-null runs so missing values render gaps. */
function contiguousSegments(points: ChartPoint[]): IndexedPoint[][] {
  const segments: IndexedPoint[][] = [];
  let current: IndexedPoint[] = [];
  for (let i = 0; i < points.length; i += 1) {
    const p = points[i];
    if (p && p.value !== null) {
      current.push({ index: i, label: p.label, value: p.value });
    } else if (current.length > 0) {
      segments.push(current);
      current = [];
    }
  }
  if (current.length > 0) segments.push(current);
  return segments;
}

export function PanelLineChart({
  title,
  seriesLabel,
  unit,
  target,
  targetLabel,
  points,
}: {
  title?: string | undefined;
  seriesLabel?: string | undefined;
  unit?: string | undefined;
  target?: number | undefined;
  targetLabel?: string | undefined;
  points: ChartPoint[];
}) {
  const [box, width] = useContainerWidth();
  const [activeIndex, setActiveIndex] = useState<number | null>(null);

  const segments = contiguousSegments(points);
  const validPoints = segments.flat();

  if (validPoints.length === 0) {
    return (
      <div className="a2ui-chart a2ui-chart-empty">
        {title ? <p className="a2ui-chart-title">{title}</p> : null}
        <p className="a2ui-muted">No chart data.</p>
      </div>
    );
  }

  const plotW = Math.max(40, width - PAD.left - PAD.right);
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  const suffix = unit ? ` ${unit}` : "";
  const hasTarget = typeof target === "number" && Number.isFinite(target);

  const values = validPoints.map((p) => p.value);
  if (hasTarget) values.push(target);
  let v0 = Math.min(...values);
  let v1 = Math.max(...values);
  if (v0 === v1) {
    v0 -= 1;
    v1 += 1;
  } else {
    const pad = (v1 - v0) * 0.12;
    v0 -= pad;
    v1 += pad;
  }

  const x = (i: number) =>
    points.length === 1
      ? PAD.left + plotW / 2
      : PAD.left + (i / (points.length - 1)) * plotW;
  const y = (v: number) => PAD.top + (1 - (v - v0) / (v1 - v0)) * plotH;

  const baseY = (PAD.top + plotH).toFixed(1);
  const segmentPaths = segments.map((seg) => {
    const line = seg
      .map(
        (p, idx) =>
          `${idx === 0 ? "M" : "L"}${x(p.index).toFixed(1)},${y(p.value).toFixed(1)}`,
      )
      .join("");
    const first = seg[0];
    const last = seg[seg.length - 1];
    const area =
      seg.length > 1 && first && last
        ? `${line}L${x(last.index).toFixed(1)},${baseY}L${x(first.index).toFixed(1)},${baseY}Z`
        : "";
    return { seg, line, area };
  });

  const ticks = [v0, (v0 + v1) / 2, v1];
  const firstPoint = points[0];
  const midIndex = Math.floor((points.length - 1) / 2);
  const midPoint = points[midIndex];
  const lastPoint = points[points.length - 1];
  const latestValid = validPoints[validPoints.length - 1];
  const active = activeIndex !== null ? (points[activeIndex] ?? null) : null;
  const showAllDots = points.length * DOT_SPACE <= plotW;

  const pickIndex = (clientX: number, rect: DOMRect): number => {
    if (points.length <= 1 || rect.width <= 0) return 0;
    const rel = clientX - rect.left - PAD.left;
    const frac = Math.max(0, Math.min(1, rel / plotW));
    return Math.round(frac * (points.length - 1));
  };

  const readoutText = active
    ? active.value !== null
      ? `${active.label}: ${formatNum(active.value)}${suffix}`
      : `${active.label}: No data`
    : latestValid
      ? `Latest (${latestValid.label}): ${formatNum(latestValid.value)}${suffix}`
      : "";

  return (
    <div className="a2ui-chart">
      <div className="a2ui-chart-head">
        {title ? <p className="a2ui-chart-title">{title}</p> : null}
        <p className="a2ui-chart-readout num" aria-live="polite">
          {readoutText}
        </p>
      </div>
      {hasTarget || seriesLabel ? (
        <div className="a2ui-chart-legend">
          {seriesLabel ? (
            <span className="a2ui-legend-series">{seriesLabel}</span>
          ) : null}
          {hasTarget ? (
            <span className="a2ui-legend-target">
              {targetLabel ?? "Target"} ({formatNum(target)}
              {suffix})
            </span>
          ) : null}
        </div>
      ) : null}
      <div className="a2ui-chart-canvas" ref={box}>
        <svg
          width={width}
          height={HEIGHT}
          viewBox={`0 0 ${String(width)} ${String(HEIGHT)}`}
          role="slider"
          tabIndex={0}
          aria-valuemin={0}
          aria-valuemax={points.length - 1}
          aria-valuenow={activeIndex ?? latestValid?.index ?? 0}
          aria-valuetext={readoutText}
          onKeyDown={(e) => {
            const index = activeIndex ?? latestValid?.index ?? 0;
            const keys: Record<string, number> = {
              ArrowRight: index + 1,
              ArrowUp: index + 1,
              ArrowLeft: index - 1,
              ArrowDown: index - 1,
              Home: 0,
              End: points.length - 1,
            };
            const next = keys[e.key];
            if (typeof next === "number") {
              e.preventDefault();
              setActiveIndex(Math.max(0, Math.min(points.length - 1, next)));
            }
          }}
          onBlur={() => {
            setActiveIndex(null);
          }}
          aria-label={`${title ?? "Line chart"}, ${String(validPoints.length)} points${latestValid ? `, latest ${formatNum(latestValid.value)}${suffix}` : ""}`}
          onPointerMove={(e) => {
            setActiveIndex(
              pickIndex(e.clientX, e.currentTarget.getBoundingClientRect()),
            );
          }}
          onPointerDown={(e) => {
            setActiveIndex(
              pickIndex(e.clientX, e.currentTarget.getBoundingClientRect()),
            );
          }}
          onPointerLeave={() => {
            setActiveIndex(null);
          }}
        >
          {ticks.map((v, i) => (
            <g key={i} className="a2ui-chart-grid">
              <line x1={PAD.left} x2={PAD.left + plotW} y1={y(v)} y2={y(v)} />
              <text x={PAD.left - 6} y={y(v)} dy="0.32em" textAnchor="end">
                {formatNum(v)}
              </text>
            </g>
          ))}
          {segmentPaths.map(({ area }, i) =>
            area ? (
              <path
                key={`a${String(i)}`}
                className="a2ui-chart-area"
                d={area}
              />
            ) : null,
          )}
          {hasTarget ? (
            <line
              className="a2ui-chart-target"
              x1={PAD.left}
              x2={PAD.left + plotW}
              y1={y(target)}
              y2={y(target)}
            />
          ) : null}
          {activeIndex !== null ? (
            <line
              className="a2ui-chart-cross"
              x1={x(activeIndex)}
              x2={x(activeIndex)}
              y1={PAD.top}
              y2={PAD.top + plotH}
            />
          ) : null}
          {segmentPaths.map(({ seg, line }, i) =>
            seg.length > 1 ? (
              <path
                key={`l${String(i)}`}
                className="a2ui-chart-line"
                d={line}
              />
            ) : null,
          )}
          {validPoints.map((p) => {
            const isolated =
              (points[p.index - 1]?.value ?? null) === null &&
              (points[p.index + 1]?.value ?? null) === null;
            const isLatest = latestValid?.index === p.index;
            return showAllDots ||
              isolated ||
              p.index === activeIndex ||
              isLatest ? (
              <circle
                key={p.index}
                className="a2ui-chart-dot"
                cx={x(p.index)}
                cy={y(p.value)}
                r={p.index === activeIndex ? 5 : 3.5}
              />
            ) : null;
          })}
          <g className="a2ui-chart-axis">
            {firstPoint ? (
              <text x={PAD.left} y={HEIGHT - 6} textAnchor="start">
                {firstPoint.label}
              </text>
            ) : null}
            {midPoint && points.length > 2 && plotW >= 200 ? (
              <text x={x(midIndex)} y={HEIGHT - 6} textAnchor="middle">
                {midPoint.label}
              </text>
            ) : null}
            {lastPoint && points.length > 1 ? (
              <text x={PAD.left + plotW} y={HEIGHT - 6} textAnchor="end">
                {lastPoint.label}
              </text>
            ) : null}
          </g>
        </svg>
      </div>
    </div>
  );
}
