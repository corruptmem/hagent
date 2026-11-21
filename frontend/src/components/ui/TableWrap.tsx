import { useRef, type ReactNode } from "react";
import { useScrollFocus } from "./useScrollFocus";

/**
 * A scroll container for a wide table. At phone width the table scrolls
 * sideways inside the container, and the page does not. The container
 * takes the keyboard focus while it scrolls.
 */
export function TableWrap({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useScrollFocus(ref);
  return (
    <div ref={ref} className="table-wrap">
      {children}
    </div>
  );
}
