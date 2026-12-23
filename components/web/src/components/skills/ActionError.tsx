import { useEffect, useRef } from "react";
import { ErrorMessage } from "../ErrorMessage";

/** The error of the button under a long text (TASK-230). It stands next to
 * the button and scrolls into view. */
export function ActionError({
  error,
  title,
}: {
  error: unknown;
  /** What did not work. It stands above the error. */
  title?: string;
}) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = box.current;
    // jsdom has no scrollIntoView.
    if (error && el && typeof el.scrollIntoView === "function") {
      el.scrollIntoView({ block: "center" });
    }
  }, [error]);
  return (
    <div ref={box} className="action-error">
      {error && title ? <p>{title}</p> : null}
      <ErrorMessage error={error} />
    </div>
  );
}
