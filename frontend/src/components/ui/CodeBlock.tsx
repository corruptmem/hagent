import { useRef, type ReactNode } from "react";
import { useScrollFocus } from "./useScrollFocus";

/**
 * A block of code or JSON on a sunken surface. It scrolls when the content
 * is long, and then takes the keyboard focus. `variant` selects the
 * maximum height: `json` (320 px) or `content` (480 px).
 */
export function CodeBlock({
  children,
  label,
  variant = "json",
}: {
  children: ReactNode;
  label?: string | undefined;
  variant?: "json" | "content";
}) {
  const ref = useRef<HTMLPreElement>(null);
  useScrollFocus(ref);
  return (
    <pre ref={ref} className={variant} aria-label={label}>
      {children}
    </pre>
  );
}
