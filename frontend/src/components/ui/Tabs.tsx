import type { ReactNode } from "react";

/**
 * A tab bar. The children are router links with `activeProps` that set
 * the `active` class. The bar scrolls sideways at phone width, so the
 * page does not.
 */
export function Tabs({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <nav className="tabs" aria-label={label}>
      {children}
    </nav>
  );
}
