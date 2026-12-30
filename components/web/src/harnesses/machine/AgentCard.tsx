/**
 * The card of an agent message that needs the operator (TASK-210.22): a
 * question or an approval request (amber) or a critical notice (red). A
 * small header line has the icon, the name and "pinned", which opens the
 * pins panel. The main text is below it.
 */
import { useLayoutEffect, useRef, type ReactNode } from "react";
import { PathIcon } from "./PathIcon";
import { useMachineNav } from "./nav";

const KINDS = {
  question: {
    label: "Question",
    tone: "ask",
    icon: "M12 3v10M8 7l4-4 4 4M5 21h14",
  },
  request: {
    label: "Approval request",
    tone: "ask",
    icon: "M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6zM9 12l2 2 4-4",
  },
  critical: {
    label: "Critical",
    tone: "critical",
    icon: "M12 3l10 18H2zM12 10v4.5M12 17.5v.1",
  },
  notice: {
    label: "Notice",
    tone: "notice",
    icon: "M15 3l6 6-3 1-4 4 1 5-2 2-4-6-6 6M9 9l4-4",
  },
} as const;

export function AgentCard({
  kind,
  pinned,
  critical = false,
  hold,
  aside,
  name,
  label: text,
  row,
  children,
}: {
  kind: keyof typeof KINDS;
  pinned: boolean;
  /** A question can also be critical. */
  critical?: boolean;
  /**
   * The ID of an open request. The chat does not move while the pointer is on
   * the card, and a field of the card keeps the focus when the card mounts
   * again.
   */
  hold?: string | undefined;
  /** The text at the right of the header line. */
  aside?: ReactNode;
  /** The accessible name, for a list of cards. The kind by default. */
  name?: string;
  /** The text of the header line. The kind by default. */
  label?: string | undefined;
  /** The ID of the row, for a list of cards (`rowFocus.ts`). */
  row?: string;
  children: ReactNode;
}) {
  const { icon, tone } = KINDS[kind];
  const label = text ?? KINDS[kind].label;
  const { inPins } = useMachineNav();
  const red = critical || tone === "critical";
  const ref = useKeptFocus(hold);
  return (
    <section
      className={`agent-card ${red ? "critical" : tone}`}
      aria-label={name ?? label}
      data-row={row}
      ref={ref}
      data-hold={hold}
      tabIndex={row === undefined ? undefined : -1}
      // In the pins panel the operator looks at it already.
      role={red && pinned && !inPins ? "alert" : undefined}
    >
      <header className="agent-card-head">
        <PathIcon path={icon} size={13} />
        <span>
          {critical && kind !== "critical"
            ? `Critical ${label.toLowerCase()}`
            : label}
          {pinned && !inPins ? (
            <>
              {" · "}
              <PinnedLabel />
            </>
          ) : null}
        </span>
        {aside ? <span className="agent-card-aside">{aside}</span> : null}
      </header>
      {children}
    </section>
  );
}

// The label of the field that had the focus when its card went.
const lostFocus = new Map<string, string>();

function useKeptFocus(id: string | undefined) {
  const ref = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const card = ref.current;
    if (!card || !id) return;
    const label = lostFocus.get(id);
    lostFocus.delete(id);
    // Never take the focus from another place.
    if (label && document.activeElement === document.body)
      card
        .querySelector<HTMLElement>(`[aria-label="${label}"]`)
        ?.focus({ preventScroll: true });
    return () => {
      const found = document.activeElement;
      const name = found?.getAttribute("aria-label");
      if (name && card.contains(found)) lostFocus.set(id, name);
    };
  }, [id]);
  return ref;
}

/** The word "pinned": a button that opens the pins panel. */
export function PinnedLabel() {
  const nav = useMachineNav();
  return (
    <button
      type="button"
      className="pinned-label"
      title="Open /pins"
      onClick={() => {
        nav.open("pins");
      }}
    >
      pinned
    </button>
  );
}
