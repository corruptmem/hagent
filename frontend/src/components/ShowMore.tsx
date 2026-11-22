import { useState, type ReactNode } from "react";
import { NOTES } from "../help";

/**
 * A long text, cut with a "Show more" button (task-44). `cut` is the
 * short form, or null when the text is short enough. `render` draws the
 * short or the full text. The full text renders only after a click, so
 * a long reply or tool result costs little until the person opens it.
 */
export function ShowMore({
  full,
  cut,
  render,
}: {
  full: string;
  cut: string | null;
  render: (text: string) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  if (cut == null) return <>{render(full)}</>;
  return (
    <div className="show-more">
      {render(open ? full : cut)}
      {open ? null : (
        <span className="show-more-fade" aria-hidden="true">
          …
        </span>
      )}
      <button
        type="button"
        className="link"
        aria-expanded={open}
        title={NOTES.chatShowMore}
        onClick={() => {
          setOpen(!open);
        }}
      >
        {open ? "Show less" : "Show more"}
      </button>
    </div>
  );
}
