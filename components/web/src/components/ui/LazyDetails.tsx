import { useState, type ReactNode } from "react";

/**
 * A disclosure that renders its content only while it is open. Use it for
 * large content, for example a long tool result, so that a closed item
 * costs nothing. `children` is a function for the same reason. The browser
 * opens and closes the element (also find in page); `onToggle` follows it.
 */
export function LazyDetails({
  summary,
  children,
  className,
}: {
  summary: ReactNode;
  children: () => ReactNode;
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  return (
    <details
      className={className}
      onToggle={(e) => {
        setOpen(e.currentTarget.open);
      }}
    >
      <summary>{summary}</summary>
      {open ? children() : null}
    </details>
  );
}
