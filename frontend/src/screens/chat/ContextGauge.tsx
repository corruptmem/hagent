import type { ContextReading } from "../../api/transcript";
import { NOTES } from "../../help";

/** Tokens in thousands, for example "190k". */
function thousands(tokens: number): string {
  return `${String(Math.round(tokens / 1000))}k`;
}

const R = 14;
const ROUND = 2 * Math.PI * R;

/**
 * A ring in the composer toolbar: how full the context of the model is
 * (TASK-121, TASK-161). 100% is the effective limit, where the automatic
 * compaction starts. The hover text gives the tokens.
 */
export function ContextGauge({ reading }: { reading: ContextReading | null }) {
  if (!reading) return null;
  const percent = Math.round(reading.fraction * 100);
  const text = `${reading.resolved ? "" : "~"}${String(percent)}%`;
  const title = [
    `Context ${text} - ${thousands(reading.used_tokens)} of ${thousands(reading.limit_tokens)} before compaction.`,
    NOTES.contextGauge,
  ];
  if (!reading.resolved) title.push(NOTES.contextGuess);
  const filled = (Math.min(100, percent) / 100) * ROUND;
  const tone = percent >= 80 ? "high" : percent >= 40 ? "mid" : "low";
  return (
    <span
      className={`context-ring tone-${tone}`}
      title={title.join(" ")}
      role="meter"
      aria-label="Context"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.min(100, percent)}
      aria-valuetext={`Context ${text}`}
    >
      <svg width="16" height="16" viewBox="0 0 36 36" aria-hidden="true">
        <circle className="ring-track" cx="18" cy="18" r={R} />
        <circle
          className="ring-fill"
          cx="18"
          cy="18"
          r={R}
          strokeDasharray={`${String(filled)} ${String(ROUND)}`}
          transform="rotate(-90 18 18)"
        />
      </svg>
      <span>{text}</span>
    </span>
  );
}
