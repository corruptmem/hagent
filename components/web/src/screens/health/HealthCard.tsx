/** The parts of each card of the System health page. */
import type { ReactNode } from "react";

export function HealthCard({
  title,
  label,
  aside,
  children,
}: {
  title: string;
  label?: string;
  aside?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="card health-card" aria-label={label ?? title}>
      <header className="health-card-head">
        <h2>{title}</h2>
        {aside}
      </header>
      {children}
    </section>
  );
}

/** One status line with a coloured dot. */
export function StatusLine({
  tone,
  label,
  quiet = false,
  children,
}: {
  tone: "success" | "warning" | "error" | "neutral";
  label: string;
  /** No screen reader announcement of a change: for a text that can
   * change each second. */
  quiet?: boolean;
  children: ReactNode;
}) {
  return (
    <p
      className={`health-line ${tone}`}
      role="status"
      aria-label={label}
      aria-live={quiet ? "off" : undefined}
    >
      {children}
    </p>
  );
}
