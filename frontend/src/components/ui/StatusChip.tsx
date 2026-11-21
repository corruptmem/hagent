import type { ReactNode } from "react";

export type Tone = "neutral" | "info" | "success" | "warning" | "error";

/** A small coloured label for a state, for example "off" or "error". */
export function StatusChip({
  tone = "neutral",
  children,
  title,
}: {
  tone?: Tone;
  children: ReactNode;
  title?: string;
}) {
  return (
    <span className={`badge ${tone}`} title={title}>
      {children}
    </span>
  );
}
