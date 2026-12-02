import type { ContextReading } from "../../api/transcript";
import { NOTES } from "../../help";

/** A short line: how full the context of the model is (TASK-121). */
export function ContextGauge({ reading }: { reading: ContextReading | null }) {
  if (!reading) return null;
  const percent = Math.min(100, Math.round(reading.fraction * 100));
  const tokens = `${reading.used_tokens.toLocaleString("en")} of ${reading.window_tokens.toLocaleString("en")} tokens.`;
  const title = [NOTES.contextGauge, tokens];
  if (!reading.resolved) title.push(NOTES.contextGuess);
  return (
    <p className="chat-context muted" title={title.join(" ")}>
      <meter
        min={0}
        max={100}
        low={40}
        high={80}
        optimum={0}
        value={percent}
        aria-label="Context"
      />
      <span>
        Context {reading.resolved ? "" : "~"}
        {percent}%
      </span>
    </p>
  );
}
