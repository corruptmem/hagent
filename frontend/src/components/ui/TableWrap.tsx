import type { ReactNode } from "react";

/**
 * A scroll container for a wide table. At phone width the table scrolls
 * sideways inside the container, and the page does not.
 */
export function TableWrap({ children }: { children: ReactNode }) {
  return <div className="table-wrap">{children}</div>;
}
