import type { ContextReading } from "../../api/transcript";
import { NOTES } from "../../help";

/** Tokens in thousands, for example "190k". */
function thousands(tokens: number): string {
  return `${String(Math.round(tokens / 1000))}k`;
}

/**
 * A short line: how full the context of the model is (TASK-121). 100% is
 * the effective limit, where the automatic compaction starts. The hover
 * text gives the tokens.
 */
export function ContextGauge({ reading }: { reading: ContextReading | null }) {
  if (!reading) return null;
  const percent = Math.round(reading.fraction * 100);
  const label = `Context ${reading.resolved ? "" : "~"}${String(percent)}%`;
  const title = [
    `${label} - ${thousands(reading.used_tokens)} of ${thousands(reading.limit_tokens)} before compaction.`,
    NOTES.contextGauge,
  ];
  if (!reading.resolved) title.push(NOTES.contextGuess);
  return (
    <p className="chat-context muted" title={title.join(" ")}>
      <meter
        min={0}
        max={100}
        low={40}
        high={80}
        optimum={0}
        value={Math.min(100, percent)}
        aria-label="Context"
      />
      <span>{label}</span>
    </p>
  );
}
