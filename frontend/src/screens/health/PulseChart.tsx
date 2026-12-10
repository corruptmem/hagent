import { barTone, SLOW_MS } from "../../pulse";

/** The bar height of one ms: 0.5 px, so the 150 ms line is at 75 px. */
const PX_PER_MS = 0.5;

/**
 * A bar chart of pulses (TASK-231.1): one bar for each second, oldest on
 * the left. The colour of a bar says Slow (above `SLOW_MS`) or stall
 * (above the stall threshold). Plain spans, no chart library. The chart is
 * decoration only: the figures beside it carry the values.
 */
export function PulseChart({
  values,
  stallMs,
  height,
  slots,
  line = false,
}: {
  values: readonly (number | null)[];
  stallMs: number;
  /** The height of the chart in px. A higher bar is cut. */
  height: number;
  /** The number of bars: the chart fills from the right. */
  slots: number;
  /** Show the dashed line at `SLOW_MS`. */
  line?: boolean;
}) {
  const shown = values.slice(-slots);
  const empty = Array.from({ length: slots - shown.length }, () => null);
  const bars = [...empty, ...shown];
  const lineAt = SLOW_MS * PX_PER_MS;
  return (
    <div
      className="pulse-chart"
      aria-hidden="true"
      style={{ height: `${String(height)}px` }}
    >
      {line && lineAt < height ? (
        <>
          <span
            className="pulse-line"
            style={{ bottom: `${String(lineAt)}px` }}
          />
          <span
            className="pulse-line-label"
            style={{ bottom: `${String(lineAt + 3)}px` }}
          >
            {SLOW_MS} ms
          </span>
        </>
      ) : null}
      {bars.map((ms, index) => (
        <span
          // The bars move left each second: the slot is the key.
          key={index}
          className={
            ms == null ? "pulse-bar none" : `pulse-bar ${barTone(ms, stallMs)}`
          }
          style={
            ms == null
              ? undefined
              : {
                  height: `${String(Math.max(3, Math.min(height, ms * PX_PER_MS)))}px`,
                }
          }
        />
      ))}
    </div>
  );
}
