import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type FocusEvent,
  type KeyboardEvent,
  type PointerEvent,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import type { ContextReading } from "../../api/transcript";
import { usageTodayQuery, type BudgetUse } from "../../api/usage";
import { TURN_TEXT } from "../../help";
import {
  chatTime,
  formatCount,
  formatTokens,
  formatUsd,
} from "../inspect/format";

// The status next to Send (TASK-162, design board "Heating Controller
// (code): live turns, dark"): the context ring with its percentage, and a
// small bar with the spend of the agent today against its daily budget.
// Hover, focus or a tap opens a popover with three sections: the context,
// the budgets of the agent and of the installation, and the calls and
// tokens of the agent today. A turn start or end refreshes the numbers,
// and a slow poll keeps them fresh.

const T = TURN_TEXT.status;
const R = 14;
const ROUND = 2 * Math.PI * R;

/** A whole dollar amount without cents: "$50", else "$26.70". */
function usd(value: number): string {
  return Number.isInteger(value) ? `$${String(value)}` : formatUsd(value);
}

function tone(fraction: number): string {
  return fraction >= 1 ? "error" : fraction >= 0.8 ? "warning" : "primary";
}

/**
 * A small bar of a budget: the spent part solid, the reserved part (an
 * estimate of the calls that run now) lighter after it.
 */
function Bar({
  fraction,
  held = 0,
}: {
  fraction: number;
  /** The reserved part, as a fraction of the budget. */
  held?: number;
}) {
  const clamp = (x: number) => Math.max(0, Math.min(1, x));
  const solid = clamp(fraction) * 100;
  const light = clamp(fraction + held) * 100 - solid;
  const t = tone(fraction + held);
  return (
    <span className="meter-bar" aria-hidden="true">
      <span
        className={`meter-fill tone-${t}`}
        style={{ width: `${String(solid)}%` }}
      />
      {light > 0 ? (
        <span
          className={`meter-fill meter-held tone-${t}`}
          style={{ width: `${String(light)}%` }}
        />
      ) : null}
    </span>
  );
}

function Row({
  label,
  value,
  bar,
  link,
}: {
  label: string;
  value: string;
  bar?: ReactNode;
  link?: ReactNode;
}) {
  return (
    <div className="pop-row">
      <div className="pop-line">
        <span className="pop-label">
          {label}
          {link}
        </span>
        <span className="pop-value">{value}</span>
      </div>
      {bar}
    </div>
  );
}

function Part({
  title,
  link,
  children,
}: {
  title: string;
  link?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="pop-section" aria-label={title}>
      <div className="pop-head">
        <span className="pop-title">{title}</span>
        {link}
      </div>
      {children}
    </section>
  );
}

/** The used part of a budget: the spent amount and the reservations. The
 * budget check counts both. */
function used(b: BudgetUse): number {
  return b.spent_usd + b.reserved_usd;
}

function BudgetBar({ b }: { b: BudgetUse }) {
  if (b.budget_usd <= 0) return <Bar fraction={1} />;
  return (
    <Bar
      fraction={b.spent_usd / b.budget_usd}
      held={b.reserved_usd / b.budget_usd}
    />
  );
}

function usedText(b: BudgetUse): string {
  return `${usd(used(b))} ${T.used.toLowerCase()} of ${usd(b.budget_usd)}`;
}

/**
 * Why the popover is open. One state, so that a second click or tap on
 * the button always closes it:
 * - `hover`: a mouse pointer is over the button or the popover;
 * - `focus`: the keyboard moved the focus to the button;
 * - `pinned`: a click or a tap opened it.
 */
type Mode = "closed" | "hover" | "focus" | "pinned";

/** The place of the popover on the screen: above the composer. */
interface Place {
  bottom: number;
  right: number;
  left: number | null;
}

/** Whether the focus of an element came from the keyboard. */
function focusVisible(el: Element): boolean {
  try {
    return el.matches(":focus-visible");
  } catch {
    // An old engine does not know the selector.
    return false;
  }
}

/** The phone layout: the popover takes the width of the screen. */
const PHONE = 720;

function placeOf(button: HTMLElement): Place {
  const box = button.closest(".composer-box") ?? button;
  const top = box.getBoundingClientRect().top;
  const bottom = Math.max(8, window.innerHeight - top + 10);
  if (window.innerWidth <= PHONE) return { bottom, right: 12, left: 12 };
  const right = Math.max(
    12,
    window.innerWidth - button.getBoundingClientRect().right - 40,
  );
  return { bottom, right, left: null };
}

export function StatusPopover({
  agentId,
  reading,
  onCompact,
}: {
  agentId: string;
  reading: ContextReading | null;
  /** Run /compact, or null when the command is not there. */
  onCompact: (() => void) | null;
}) {
  const usage = useQuery(usageTodayQuery(agentId));
  const [mode, setMode] = useState<Mode>("closed");
  const [place, setPlace] = useState<Place | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLElement>(null);
  const leave = useRef<number | null>(null);
  const popId = useId();
  const open = mode !== "closed";

  const inside = (node: EventTarget | null) =>
    node instanceof Node &&
    (button.current?.contains(node) === true ||
      pop.current?.contains(node) === true);

  const cancelLeave = () => {
    if (leave.current != null) window.clearTimeout(leave.current);
    leave.current = null;
  };
  // A mouse that leaves the button for the popover keeps it open: the
  // close waits a moment for the pointer to arrive.
  const hoverOut = (e: PointerEvent) => {
    if (e.pointerType !== "mouse") return;
    cancelLeave();
    leave.current = window.setTimeout(() => {
      setMode((m) => (m === "hover" ? "closed" : m));
    }, 150);
  };
  const hoverIn = (e: PointerEvent) => {
    // A touch gives no hover: a tap is a click.
    if (e.pointerType !== "mouse") return;
    cancelLeave();
    setMode((m) => (m === "closed" ? "hover" : m));
  };
  useEffect(() => cancelLeave, []);

  // The popover is in a portal on the body, so that no blurred box of the
  // composer clips it or becomes its containing block. It follows the
  // button on a resize or a scroll.
  useLayoutEffect(() => {
    if (!open) return;
    const update = () => {
      if (button.current) setPlace(placeOf(button.current));
    };
    update();
    window.addEventListener("resize", update);
    window.addEventListener("scroll", update, true);
    return () => {
      window.removeEventListener("resize", update);
      window.removeEventListener("scroll", update, true);
    };
  }, [open]);

  // A tap outside closes the popover.
  useEffect(() => {
    if (!open) return;
    const close = (e: globalThis.PointerEvent) => {
      if (!inside(e.target)) setMode("closed");
    };
    document.addEventListener("pointerdown", close);
    return () => {
      document.removeEventListener("pointerdown", close);
    };
  });

  const closeOnEscape = (e: KeyboardEvent) => {
    if (e.key === "Escape" && open) {
      e.stopPropagation();
      setMode("closed");
      button.current?.focus();
    }
  };
  const blur = (e: FocusEvent) => {
    if (!inside(e.relatedTarget) && mode === "focus") setMode("closed");
  };

  const data = usage.data;
  const percent = reading ? Math.round(reading.fraction * 100) : null;
  const ctxText =
    percent == null
      ? "–"
      : `${reading?.resolved === false ? "~" : ""}${String(percent)}%`;
  const filled = (Math.min(100, percent ?? 0) / 100) * ROUND;
  const agentBudget = data?.agent;
  const label = [
    `Status and usage: context ${ctxText}`,
    agentBudget
      ? `budget ${usd(used(agentBudget))} of ${usd(agentBudget.budget_usd)}`
      : null,
  ]
    .filter(Boolean)
    .join(", ");
  const u = data?.usage;
  const cache =
    u && u.input_tokens > 0
      ? ` · ${String(Math.round((u.cache_read_tokens / u.input_tokens) * 100))}% ${T.fromCache}`
      : "";
  const popover =
    open && place ? (
      <section
        ref={pop}
        id={popId}
        aria-label="Status and usage"
        className="status-pop"
        style={{
          bottom: place.bottom,
          right: place.right,
          left: place.left ?? undefined,
        }}
        onPointerEnter={hoverIn}
        onPointerLeave={hoverOut}
        onKeyDown={closeOnEscape}
        onBlur={blur}
      >
        <div className="pop-top">
          <strong>{T.title}</strong>
          {usage.dataUpdatedAt ? (
            <span className="meta">
              updated {chatTime(new Date(usage.dataUpdatedAt).toISOString())}
            </span>
          ) : null}
        </div>
        <Part
          title={T.context}
          link={
            onCompact ? (
              <button type="button" className="link" onClick={onCompact}>
                {T.compact}
              </button>
            ) : null
          }
        >
          {reading ? (
            <Row
              label={T.used}
              value={`${formatTokens(reading.used_tokens)} of ${formatTokens(reading.limit_tokens)} tokens · ${ctxText}`}
              bar={<Bar fraction={reading.fraction} />}
            />
          ) : (
            <p className="meta">{T.noReading}</p>
          )}
        </Part>
        {data ? (
          <>
            <Part title={T.budget}>
              <Row
                label={T.agentBudget}
                value={usedText(data.agent)}
                bar={<BudgetBar b={data.agent} />}
                link={
                  <Link
                    to="/agents/$agentId/chat"
                    params={{ agentId }}
                    search={{ view: "definition" }}
                    className="pop-link"
                    aria-label={T.changeAgent}
                  >
                    {T.change}
                  </Link>
                }
              />
              <Row
                label={T.installation}
                value={usedText(data.installation)}
                bar={<BudgetBar b={data.installation} />}
                link={
                  <Link
                    to="/settings"
                    className="pop-link"
                    aria-label={T.changeInstallation}
                  >
                    {T.change}
                  </Link>
                }
              />
            </Part>
            <Part
              title={T.agent}
              link={
                <Link
                  to="/agents/$agentId/report"
                  params={{ agentId }}
                  className="pop-link"
                >
                  {T.report}
                </Link>
              }
            >
              <Row
                label={T.calls}
                value={formatCount(data.usage.model_calls)}
              />
              <Row
                label={T.input}
                value={`${formatTokens(data.usage.input_tokens)}${cache}`}
              />
              <Row
                label={T.output}
                value={formatTokens(data.usage.output_tokens)}
              />
              <Row
                label={T.reasoning}
                value={formatTokens(data.usage.reasoning_tokens)}
              />
            </Part>
          </>
        ) : null}
      </section>
    ) : null;
  return (
    <span className="status-wrap" onKeyDown={closeOnEscape}>
      <button
        ref={button}
        type="button"
        className="ghost status-button"
        aria-expanded={open}
        aria-controls={open ? popId : undefined}
        aria-label={label}
        title={T.help}
        onPointerEnter={hoverIn}
        onPointerLeave={hoverOut}
        onFocus={(e) => {
          // A focus from the keyboard opens the popover; the focus of a
          // click does not, so that the click alone decides.
          if (focusVisible(e.currentTarget))
            setMode((m) => (m === "closed" ? "focus" : m));
        }}
        onBlur={blur}
        onClick={() => {
          cancelLeave();
          setMode((m) => (m === "pinned" ? "closed" : "pinned"));
        }}
      >
        <span className={`status-ring tone-${tone((percent ?? 0) / 100)}`}>
          <svg width="16" height="16" viewBox="0 0 36 36" aria-hidden="true">
            <circle className="ring-track" cx="18" cy="18" r={R} />
            <circle
              className="ring-fill"
              cx="18"
              cy="18"
              r={R}
              strokeDasharray={`${String(filled)} ${String(ROUND)}`}
              transform="rotate(-90 18 18)"
            />
          </svg>
          {ctxText}
        </span>
        {agentBudget ? (
          <>
            <span className="status-divider" aria-hidden="true" />
            <span className="status-budget">
              <BudgetBar b={agentBudget} />
              <span>
                {usd(used(agentBudget))} / {usd(agentBudget.budget_usd)}
              </span>
            </span>
          </>
        ) : null}
      </button>
      {popover ? createPortal(popover, document.body) : null}
    </span>
  );
}
