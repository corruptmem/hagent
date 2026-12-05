import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import type { ContextReading } from "../../api/transcript";
import { usageTodayQuery, type BudgetUse } from "../../api/usage";
import { TURN_TEXT } from "../../help";
import {
  clockTime,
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

function Bar({ fraction }: { fraction: number }) {
  const width = Math.max(0, Math.min(1, fraction)) * 100;
  return (
    <span className="meter-bar" aria-hidden="true">
      <span
        className={`meter-fill tone-${tone(fraction)}`}
        style={{ width: `${String(width)}%` }}
      />
    </span>
  );
}

function Row({
  label,
  value,
  fraction,
}: {
  label: string;
  value: string;
  fraction?: number;
}) {
  return (
    <div className="pop-row">
      <div className="pop-line">
        <span className="pop-label">{label}</span>
        <span className="pop-value">{value}</span>
      </div>
      {fraction != null ? <Bar fraction={fraction} /> : null}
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

function spent(b: BudgetUse): number {
  return b.spent_usd + b.reserved_usd;
}

function share(b: BudgetUse): number {
  return b.budget_usd > 0 ? spent(b) / b.budget_usd : 1;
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
  const [pinned, setPinned] = useState(false);
  const [hover, setHover] = useState(false);
  const [focus, setFocus] = useState(false);
  const wrap = useRef<HTMLSpanElement>(null);
  const popId = useId();
  const open = pinned || hover || focus;

  // A tap outside closes a pinned popover.
  useEffect(() => {
    if (!pinned) return;
    const close = (e: PointerEvent) => {
      if (!wrap.current?.contains(e.target as Node)) setPinned(false);
    };
    document.addEventListener("pointerdown", close);
    return () => {
      document.removeEventListener("pointerdown", close);
    };
  }, [pinned]);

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
      ? `budget ${usd(spent(agentBudget))} of ${usd(agentBudget.budget_usd)}`
      : null,
  ]
    .filter(Boolean)
    .join(", ");
  const u = data?.usage;
  const cache =
    u && u.input_tokens > 0
      ? ` · ${String(Math.round((u.cache_read_tokens / u.input_tokens) * 100))}% ${T.fromCache}`
      : "";
  return (
    <span
      ref={wrap}
      className="status-wrap"
      onMouseEnter={() => {
        setHover(true);
      }}
      onMouseLeave={() => {
        setHover(false);
      }}
      onFocus={() => {
        setFocus(true);
      }}
      onBlur={(e) => {
        if (!wrap.current?.contains(e.relatedTarget)) setFocus(false);
      }}
      onKeyDown={(e) => {
        if (e.key === "Escape" && open) {
          e.stopPropagation();
          setPinned(false);
          setHover(false);
          setFocus(false);
        }
      }}
    >
      <button
        type="button"
        className="ghost status-button"
        aria-expanded={open}
        aria-controls={open ? popId : undefined}
        aria-label={label}
        title={T.help}
        onClick={() => {
          setPinned(!pinned);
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
              <Bar fraction={share(agentBudget)} />
              <span>
                {usd(spent(agentBudget))} / {usd(agentBudget.budget_usd)}
              </span>
            </span>
          </>
        ) : null}
      </button>
      {open ? (
        <div
          id={popId}
          role="dialog"
          aria-label="Status and usage"
          className="status-pop"
        >
          <div className="pop-top">
            <strong>{T.title}</strong>
            {usage.dataUpdatedAt ? (
              <span className="meta">
                updated {clockTime(new Date(usage.dataUpdatedAt).toISOString())}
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
                fraction={reading.fraction}
              />
            ) : (
              <p className="meta">{T.noReading}</p>
            )}
          </Part>
          {data ? (
            <>
              <Part
                title={T.budget}
                link={
                  <Link to="/settings" className="pop-link">
                    {T.change}
                  </Link>
                }
              >
                <Row
                  label={T.agentBudget}
                  value={`${usd(spent(data.agent))} of ${usd(data.agent.budget_usd)}`}
                  fraction={share(data.agent)}
                />
                <Row
                  label={T.installation}
                  value={`${usd(spent(data.installation))} of ${usd(data.installation.budget_usd)}`}
                  fraction={share(data.installation)}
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
        </div>
      ) : null}
    </span>
  );
}
