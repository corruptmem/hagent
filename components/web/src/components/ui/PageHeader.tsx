import type { ReactNode } from "react";

/**
 * The title row of a screen, with optional actions on the right. `count`
 * shows as a pill beside the title, outside the heading, so the name of
 * the heading stays the title.
 */
export function PageHeader({
  title,
  count,
  children,
}: {
  title: ReactNode;
  count?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header className="page-header">
      <h1>{title}</h1>
      {count !== undefined && count !== null ? (
        <span className="page-header-count">{count}</span>
      ) : null}
      {children ? <div className="page-header-actions">{children}</div> : null}
    </header>
  );
}
