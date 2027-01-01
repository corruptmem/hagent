import { useLayoutEffect, useRef, useState, type RefObject } from "react";
import type { ChartPoint } from "./safety";

/**
 * Shared SVG plot for chat charts and entity history.
 *
 * Uses no chart library and only `--hg-*` design tokens. It mirrors the
 * visual style of `ValueChart.tsx`, fits phone widths cleanly with
 * `ResizeObserver`, draws a gap for any missing (`null`) reading, and
 * reports the last real value as `Latest`.
 */

const HEIGHT = 168;
const PAD = { top: 14, right: 12, bottom: 26, left: 42 };
const DOT_SPACE = 24;

function useContainerWidth(
  empty: boolean,
): [RefObject<HTMLDivElement | null>, number] {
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
  }, [empty]);
  return [ref, width];
}

function formatNum(value: number): string {
  return String(Number(value.toPrecision(6)));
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

export function PanelChart({
  kind,
  axis,
  title,
  seriesLabel,
  unit,
  target,
  targetLabel,
  points,
}: {
  kind: "bar" | "line" | "area" | "step";
  axis?: [string, string, string];
  title?: string | undefined;
  seriesLabel?: string | undefined;
  unit?: string | undefined;
  target?: number | undefined;
  targetLabel?: string | undefined;
  points: ChartPoint[];
}) {
  const [selected, setActiveIndex] = useState<number | null>(null);
  const activeIndex =
    selected !== null && selected < points.length ? selected : null;

  const bars = kind === "bar";
  const steps = kind === "step";
  const segments = contiguousSegments(points);
  const validPoints = segments.flat();
  const [box, width] = useContainerWidth(validPoints.length === 0);

  if (validPoints.length === 0) {
    return (
      <div ref={box} className="a2ui-chart a2ui-chart-empty">
        {title ? <p className="a2ui-chart-title">{title}</p> : null}
        <p className="a2ui-muted">
          {axis && points.length
            ? "This entity has no numeric history."
            : "No chart data."}
        </p>
      </div>
    );
  }

  const plotW = Math.max(40, width - PAD.left - PAD.right);
  const plotH = HEIGHT - PAD.top - PAD.bottom;
  const suffix = unit ? ` ${unit}` : "";
  const hasTarget = typeof target === "number" && Number.isFinite(target);

  const values = validPoints.map((p) => p.value);
  if (hasTarget) values.push(target);
  if (bars || kind === "area") values.push(0);
  let v0 = Math.min(...values);
  let v1 = Math.max(...values);
  if (v0 === v1) {
    const delta = Math.max(1, Math.abs(v0) * 0.05);
    v0 -= delta;
    v1 += delta;
  } else {
    const unit = 10 ** Math.floor(Math.log10(v1 - v0));
    const increment = unit / 2;
    v0 = Math.floor(v0 / increment) * increment;
    v1 = Math.ceil(v1 / increment) * increment;
  }

  const step = plotW / points.length;
  const x = (i: number) => {
    if (bars) return PAD.left + step * (i + 0.5);
    const fraction =
      points[i]?.position ??
      (points.length === 1 ? 0.5 : i / (points.length - 1));
    return PAD.left + plotW * fraction;
  };
  const y = (v: number) => PAD.top + (1 - (v - v0) / (v1 - v0)) * plotH;

  const baseY = y(Math.max(v0, Math.min(v1, 0))).toFixed(1);
  const segmentPaths = segments.map((seg) => {
    let line = seg
      .map((p, idx) =>
        steps && idx > 0
          ? `H${x(p.index).toFixed(1)}V${y(p.value).toFixed(1)}`
          : `${idx === 0 ? "M" : "L"}${x(p.index).toFixed(1)},${y(p.value).toFixed(1)}`,
      )
      .join("");
    const first = seg[0];
    const last = seg[seg.length - 1];
    if (steps && last) {
      const until =
        last.index + 1 < points.length ? x(last.index + 1) : PAD.left + plotW;
      line += `H${until.toFixed(1)}`;
    }
    const area =
      seg.length > 1 && first && last
        ? `${line}L${x(last.index).toFixed(1)},${baseY}L${x(first.index).toFixed(1)},${baseY}Z`
        : "";
    return { seg, line, area };
  });

  const ticks =
    bars && v0 < 0 && v1 > 0 && Math.min(-v0, v1) > (v1 - v0) * 0.14
      ? [v0, 0, v1]
      : [v0, (v0 + v1) / 2, v1];
  const firstPoint = points[0];
  const midIndex = Math.floor((points.length - 1) / 2);
  const midPoint = points[midIndex];
  const lastPoint = points[points.length - 1];
  const latestValid = validPoints[validPoints.length - 1];
  const active = activeIndex !== null ? (points[activeIndex] ?? null) : null;
  const showAllDots = points.length * DOT_SPACE <= plotW;

  const pickIndex = (clientX: number, rect: DOMRect): number => {
    if (points.length <= 1 || rect.width <= 0) return 0;
    const at = ((clientX - rect.left) * width) / rect.width;
    let nearest = 0;
    for (let i = 1; i < points.length; i++) {
      if (steps ? x(i) <= at : Math.abs(x(i) - at) < Math.abs(x(nearest) - at))
        nearest = i;
    }
    return nearest;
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
        <p
          className="a2ui-chart-readout num"
          aria-live={axis ? undefined : "polite"}
        >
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
          aria-label={`${title ?? kind + " chart"}, ${String(validPoints.length)} points${latestValid ? `, latest ${formatNum(latestValid.value)}${suffix}` : ""}`}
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
          onPointerLeave={(e) => {
            if (e.pointerType !== "touch") setActiveIndex(null);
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
          {kind === "area" &&
            segmentPaths.map(({ area }, i) =>
              area ? (
                <path
                  key={`a${String(i)}`}
                  className="a2ui-chart-area"
                  d={area}
                />
              ) : null,
            )}
          {bars &&
            validPoints.map((p) => {
              const barWidth = Math.min(48, step * 0.72);
              return (
                <rect
                  className="a2ui-chart-bar"
                  key={p.index}
                  x={x(p.index) - barWidth / 2}
                  y={Math.min(y(0), y(p.value))}
                  width={barWidth}
                  height={Math.abs(y(p.value) - y(0))}
                  rx={Math.min(3, barWidth / 5)}
                />
              );
            })}
          {bars && (
            <line
              className="a2ui-chart-cross"
              x1={PAD.left}
              x2={PAD.left + plotW}
              y1={y(0)}
              y2={y(0)}
            />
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
          {!bars &&
            segmentPaths.map(({ seg, line }, i) =>
              steps || seg.length > 1 ? (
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
            if (bars && p.index !== activeIndex) return null;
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
                {axis?.[0] ?? firstPoint.label.slice(0, 10)}
              </text>
            ) : null}
            {midPoint && (axis || points.length > 2) && plotW >= 200 ? (
              <text x={PAD.left + plotW / 2} y={HEIGHT - 6} textAnchor="middle">
                {axis?.[1] ?? midPoint.label.slice(0, 10)}
              </text>
            ) : null}
            {lastPoint && (axis || points.length > 1) ? (
              <text x={PAD.left + plotW} y={HEIGHT - 6} textAnchor="end">
                {axis?.[2] ?? lastPoint.label.slice(0, 10)}
              </text>
            ) : null}
          </g>
        </svg>
      </div>
      <table className="visually-hidden">
        <caption>{title ?? kind + " chart"}</caption>
        <tbody>
          {points.map((p, i) => (
            <tr key={i}>
              <th scope="row">{p.label}</th>
              <td>{p.value === null ? "No data" : String(p.value) + suffix}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
