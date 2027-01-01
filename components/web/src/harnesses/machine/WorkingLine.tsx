/**
 * The line at the end of the chat that says what the agent does now
 * (TASK-307): a small mark, a text and the time since the start. The step of the
 * turn stands above it, so the line does not repeat it.
 */
import { useEffect, useState } from "react";
import { LINE_TEXT, sinceText, type LineState } from "./workingText";

export function WorkingLine({
  state,
  since,
}: {
  state: LineState;
  since: string | null;
}) {
  return (
    <div className={`machine-activity is-${state}`}>
      <span className="machine-activity-mark" aria-hidden="true" />
      <span>{LINE_TEXT[state]}</span>
      {since ? <Elapsed since={since} /> : null}
    </div>
  );
}

/** Only this part draws again each second. */
function Elapsed({ since }: { since: string }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => {
      setNow(Date.now());
    }, 1000);
    return () => {
      clearInterval(timer);
    };
  }, []);
  return (
    <span className="machine-activity-time" aria-hidden="true">
      {sinceText(since, now)}
    </span>
  );
}
