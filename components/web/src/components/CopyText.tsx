import { useState, type RefObject } from "react";
import { PROGRAMS } from "../help";

/** A text to copy: the whole text, and a button. A tap selects all of it, so a
 * person can copy it also when the browser refuses. */
export function CopyText({
  text,
  name,
  button,
}: {
  text: string;
  /** What the button copies, for a screen reader. */
  name: string;
  button?: RefObject<HTMLButtonElement | null>;
}) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setState("copied");
    } catch {
      setState("failed");
    }
  };
  return (
    <div>
      <div className="copy-text">
        <code>{text}</code>
        <button
          ref={button}
          type="button"
          aria-label={`Copy: ${name}`}
          onClick={() => void copy()}
        >
          Copy
        </button>
      </div>
      <p role="status" className="meta copy-said">
        {state === "copied" ? PROGRAMS.copied : null}
        {state === "failed" ? PROGRAMS.copyFailed : null}
      </p>
    </div>
  );
}
