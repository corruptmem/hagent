import type { ReactNode } from "react";

/**
 * A tab bar. The children are router links with `activeProps` that set
 * the `active` class. The bar scrolls sideways at phone width, so the
 * page does not. A shadow at an edge shows that more tabs exist.
 */
export function Tabs({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <nav className="tabs scroll-x" aria-label={label}>
      {children}
    </nav>
  );
}
