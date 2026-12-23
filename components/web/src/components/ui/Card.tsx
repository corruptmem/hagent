import type { ReactNode } from "react";

/** A HA card: a surface with an optional title and actions. */
export function Card({
  title,
  actions,
  className,
  children,
  label,
}: {
  title?: ReactNode;
  actions?: ReactNode;
  className?: string;
  children: ReactNode;
  label?: string;
}) {
  return (
    <section
      className={className ? `card ${className}` : "card"}
      aria-label={label}
    >
      {title || actions ? (
        <div className="card-header">
          {title ? <h2>{title}</h2> : null}
          {actions ? <div className="card-actions">{actions}</div> : null}
        </div>
      ) : null}
      {children}
    </section>
  );
}
