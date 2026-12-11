import {
  keepPreviousData,
  useInfiniteQuery,
  useQueries,
  useQuery,
} from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import {
  use,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent,
  type ReactNode,
} from "react";
import {
  LOG_PAGE,
  invocationLogQuery,
  invocationSummaryQuery,
  invocationsQuery,
  rulesQuery,
} from "../../api/queries";
import type {
  InvocationBucket,
  InvocationFilters,
  InvocationListItem,
  InvocationSummaryParams,
} from "../../api/types";
import { Explain } from "../../components/Explain";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Intro } from "../../components/helpText";
import {
  EmptyState,
  Loading,
  PHONE_QUERY,
  StatusChip,
  statusTone,
  useMediaQuery,
} from "../../components/ui";
import {
  RANGES,
  timing,
  bucketRange,
  dayText,
  formatDuration,
  rangeSpan,
  rowTime,
  type RangeChoice,
  type RangeId,
} from "./activity";
import { AgentLink, AgentSelect, InvocationLink } from "./common";
import { formatTokens, formatUsd } from "./format";
import { InvocationSummary } from "./InvocationSummary";
import { FullTrace } from "./fullTrace";
import { useScopedAgent } from "./scope";
import { Trace } from "./Trace";
import { VirtualList } from "./VirtualList";

const PATHS = [
  "rule",
  "agent_turn",
  "fallback",
  "code",
  "conversation",
  "machine",
];
const STATUSES = [
  "queued",
  "running",
  "ok",
  "fallback",
  "error",
  "cancelled",
  "coalesced",
];
/** The height of one row of the log, in pixels (see `.activity-row`). */
const ROW_HEIGHT = 60;
/**
 * The height of one row at phone width (TASK-106): three lines, so that
 * the agent and the numbers are not cut (see `.activity-row.phone`).
 */
const PHONE_ROW_HEIGHT = 84;
// The browser keeps the choice to show the token counts.
const TOKEN_COLUMNS_KEY = "hagent.inspect.tokenColumns";

function readTokenColumns(): boolean {
  try {
    return window.localStorage.getItem(TOKEN_COLUMNS_KEY) !== "hidden";
  } catch {
    return true;
  }
}

function writeTokenColumns(show: boolean): void {
  try {
    window.localStorage.setItem(TOKEN_COLUMNS_KEY, show ? "shown" : "hidden");
  } catch {
    // No storage (private mode): the choice lasts until the page reloads.
  }
}

interface Bucket {
  start: string;
  end: string;
}

/** A link that opens the trace of an invocation in the side panel. */
function TraceRowLink({
  invocationId,
  children,
  className = "activity-time",
  title,
}: {
  invocationId: string;
  children: ReactNode;
  className?: string;
  title?: string;
}) {
  const agentId = useScopedAgent();
  const full = use(FullTrace);
  const props = {
    className,
    title,
    resetScroll: false,
    search: { trace: invocationId },
  };
  if (agentId && full)
    return (
      <Link
        to="/agents/$agentId/invocations/$invocationId"
        params={{ agentId, invocationId }}
        className={className}
        title={title}
      >
        {children}
      </Link>
    );
  return agentId ? (
    <Link to="/agents/$agentId/report" params={{ agentId }} {...props}>
      {children}
    </Link>
  ) : (
    <>{children}</>
  );
}

/**
 * A press anywhere on a row, except on a link or a button, opens the
 * trace: it presses the time link of the row. The keyboard uses the link.
 */
function openRow(e: MouseEvent<HTMLDivElement>) {
  const target = e.target as HTMLElement;
  if (target.closest("a, button")) return;
  e.currentTarget.querySelector<HTMLAnchorElement>("a.activity-time")?.click();
}

/** The link that closes the side panel. */
function CloseLink() {
  const agentId = useScopedAgent();
  return agentId ? (
    <Link
      to="/agents/$agentId/report"
      params={{ agentId }}
      search={{}}
      resetScroll={false}
      className="button"
    >
      Close
    </Link>
  ) : null;
}

/**
 * The trace of one invocation next to the list. At phone width it fills
 * the screen. Escape closes it.
 */
function TracePanel({
  invocationId,
  phone,
}: {
  invocationId: string;
  phone: boolean;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const navigate = useNavigate();
  const agentId = useScopedAgent();
  useEffect(() => {
    heading.current?.focus();
  }, [invocationId]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      // Escape closes an open explanation or dialog first, and clears a
      // search field. It does not close the panel at the same time.
      const target = e.target as Element | null;
      if (
        document.querySelector(
          '.explain-button[aria-expanded="true"], [role="dialog"], dialog[open]',
        ) ||
        target?.closest("input, select, textarea")
      ) {
        return;
      }
      if (agentId)
        void navigate({
          to: "/agents/$agentId/report",
          params: { agentId },
          search: {},
          resetScroll: false,
        });
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  }, [agentId, navigate]);
  return (
    <aside
      className={phone ? "trace-panel full" : "trace-panel"}
      aria-label="Invocation trace"
    >
      <header className="trace-panel-header">
        <h2 ref={heading} tabIndex={-1}>
          Trace
        </h2>
        <InvocationLink invocationId={invocationId}>
          Open full page
        </InvocationLink>
        <CloseLink />
      </header>
      <Trace key={invocationId} invocationId={invocationId} compact />
    </aside>
  );
}

/** A group of filter chips. A press selects a value; a second press clears it. */
function ChipGroup({
  label,
  values,
  value,
  counts,
  onChange,
  term,
}: {
  label: string;
  values: string[];
  value: string;
  counts?: Record<string, number | undefined> | undefined;
  onChange: (value: string) => void;
  term: "invocation.source" | "invocation.path" | "invocation.result";
}) {
  return (
    <div className="filter-chips" role="group" aria-label={label}>
      <span className="filter-chips-label">
        {label} <Explain term={term} />
      </span>
      {values.map((v) => {
        const count = counts?.[v];
        return (
          <button
            key={v}
            type="button"
            className="filter-chip"
            aria-pressed={value === v}
            onClick={() => {
              onChange(value === v ? "" : v);
            }}
          >
            {v}
            {count === undefined ? null : (
              <span className="filter-chip-count"> {count}</span>
            )}
          </button>
        );
      })}
    </div>
  );
}

/** The words of each path in a row (task-56). */
const PATH_WORDS: Record<string, string> = {
  agent_turn: "Agent turn",
  fallback: "Fallback",
  rule: "Rule",
  code: "Code",
  conversation: "Conversation",
  machine: "Machine",
};

function pathText(inv: InvocationListItem, ruleName: string | null): string {
  if (inv.path === "rule") return ruleName ? `Rule: ${ruleName}` : "Rule";
  if (!inv.path) return "–";
  return PATH_WORDS[inv.path] ?? inv.path.replace(/_/g, " ");
}

function tokenText(inv: InvocationListItem): string {
  // A chat message of a code agent: the tokens of the turns that answered.
  const t = inv.answered_by ?? inv;
  // A rule or code run calls no model: no token counts to show.
  if (t.input_tokens + t.output_tokens === 0) return "–";
  return `${formatTokens(t.uncached_input_tokens)} in · ${formatTokens(t.cache_read_tokens)} cached · ${formatTokens(t.output_tokens)} out`;
}

/** The cost of a row, and its title. A chat message of a code agent shows
 * the cost of the turns that answered it (TASK-71). */
function costOf(inv: InvocationListItem): [number, string] {
  if (!inv.answered_by) return [inv.cost_usd, "Cost"];
  const n = inv.answered_by.turns.length;
  return [
    inv.answered_by.cost_usd,
    `Cost of the ${String(n)} conversation turn${n === 1 ? "" : "s"} that answered it`,
  ];
}

/** The source of a row: a conversation turn shows its wake reasons. */
function sourceText(inv: InvocationListItem): string {
  return inv.turn ? `turn: ${inv.turn.reasons.join(", ")}` : inv.source;
}

/**
 * The invocation activity log: a summary chart of the range, filter chips,
 * the history search, and a virtualised list that loads more pages while
 * a person scrolls. A row opens the trace in a side panel
 * (`?trace=<id>`).
 *
 * The list has a fixed end time: the time of the app (`now`) when the
 * first page loaded, so the clock of the browser never counts. The change
 * events do not load every page again. While the list shows its first
 * page at the top, an event loads that page again; else a button shows
 * the new invocations. The summary loads again at most every
 * `timing.summaryMs`.
 */
export function Invocations({
  traceId,
}: { traceId?: string | undefined } = {}) {
  const scoped = useScopedAgent();
  const phone = useMediaQuery(PHONE_QUERY);
  const rowHeight = phone ? PHONE_ROW_HEIGHT : ROW_HEIGHT;
  const [agent, setAgent] = useState("");
  const [source, setSource] = useState("");
  const [path, setPath] = useState("");
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const [searchText, setSearchText] = useState("");
  const [range, setRange] = useState<RangeChoice>({
    id: "24h",
    from: "",
    to: "",
  });
  const [bucket, setBucket] = useState<Bucket | null>(null);
  // The browser time of the last reload. It sets only the start of a
  // preset range; the end of the list comes from the app.
  const [snapshot, setSnapshot] = useState(() => new Date().toISOString());
  const [showTokens, setShowTokens] = useState(readTokenColumns);
  const atTop = useRef(true);
  // A press of "Show new invocations" scrolls the list to the top.
  const [top, setTop] = useState(0);

  const refresh = useCallback(() => {
    atTop.current = true;
    setSnapshot(new Date().toISOString());
  }, []);
  /** Change a filter and load the list again from now. */
  const change =
    <T,>(set: (value: T) => void) =>
    (value: T) => {
      set(value);
      refresh();
    };

  const agentId = scoped ?? agent;
  const span = rangeSpan(range, new Date(snapshot));
  const base = useMemo(() => {
    const filters: InvocationFilters = {};
    if (agentId) filters.agent_id = agentId;
    if (source) filters.source = source;
    if (path) filters.path = path;
    if (status) filters.status = status;
    if (q) filters.q = q;
    return filters;
  }, [agentId, source, path, status, q]);
  const listFilters: InvocationFilters = {
    ...base,
    since: bucket?.start ?? span.since,
    before:
      bucket?.end ?? (span.rangeMs === undefined ? span.until : undefined),
  };
  const log = useInfiniteQuery({
    ...invocationLogQuery(listFilters),
    placeholderData: keepPreviousData,
  });

  const summaryParams: InvocationSummaryParams = { bucket: span.bucket };
  if (agentId) summaryParams.agent_id = agentId;
  if (span.rangeMs === undefined) {
    summaryParams.since = span.since;
    summaryParams.until = span.until;
  }
  const summary = useQuery(invocationSummaryQuery(summaryParams, span.rangeMs));

  // The invocations after the end of the list (`now` of the app at the
  // first page). The change events load this query again (it is below
  // "inspect"). It also tells the summary when to load again.
  const preset = range.id !== "custom";
  const live = preset && bucket === null;
  const end = log.data?.pages[0]?.now ?? "";
  const fresh = useQuery({
    ...invocationsQuery({ ...base, since: end, limit: LOG_PAGE }),
    enabled: preset && end !== "",
  });

  const items = useMemo(
    () => log.data?.pages.flatMap((page) => page.invocations) ?? [],
    [log.data],
  );
  const loaded = useMemo(() => new Set(items.map((i) => i.id)), [items]);
  const newCount = live
    ? (fresh.data ?? []).filter((i) => !loaded.has(i.id)).length
    : 0;
  const pages = log.data?.pages.length ?? 0;
  // The summary loads again after an event, at most every
  // `timing.summaryMs`: at once when the last load is old enough, else
  // once at the end of the wait.
  const summaryTimer = useRef<ReturnType<typeof setTimeout> | undefined>(
    undefined,
  );
  const { refetch: refetchSummary, dataUpdatedAt: summaryAt } = summary;
  const refreshSummary = useCallback(() => {
    if (summaryTimer.current !== undefined) return;
    const wait = summaryAt + timing.summaryMs - Date.now();
    if (wait <= 0) {
      void refetchSummary();
      return;
    }
    summaryTimer.current = setTimeout(() => {
      summaryTimer.current = undefined;
      void refetchSummary();
    }, wait);
  }, [summaryAt, refetchSummary]);
  useEffect(
    () => () => {
      clearTimeout(summaryTimer.current);
    },
    [],
  );

  // While the list shows only its first page at the top, each change
  // event loads it again: new rows show, and the rows that ran show their
  // end. The first load of `fresh` for an end time does not count as an
  // event, so the reload does not repeat.
  const seen = useRef({ end: "", at: 0 });
  const freshAt = fresh.dataUpdatedAt;
  useEffect(() => {
    if (!freshAt) return;
    const first = seen.current.end !== end;
    if (!first && seen.current.at === freshAt) return;
    seen.current = { end, at: freshAt };
    if (!first) refreshSummary();
    if (live && (newCount > 0 || !first) && pages <= 1 && atTop.current) {
      refresh();
    }
  }, [freshAt, end, live, newCount, pages, refresh, refreshSummary]);

  // When the panel closes, the focus goes back to the row that opened it,
  // or else to the list.
  const main = useRef<HTMLDivElement>(null);
  const openTrace = useRef(traceId);
  useEffect(() => {
    const closed = openTrace.current;
    openTrace.current = traceId;
    if (!closed || traceId) return;
    const box = main.current;
    const target =
      box?.querySelector<HTMLElement>(
        `[data-invocation="${closed}"] a.activity-time`,
      ) ?? box?.querySelector<HTMLElement>(".virtual-list");
    target?.focus();
  }, [traceId]);

  // The rule names of the rule answers, from the rule routes.
  const ruleAgents = useMemo(
    () => [
      ...new Set(
        items
          .filter((i) => i.path === "rule" && i.rule_id)
          .map((i) => i.agent_id),
      ),
    ],
    [items],
  );
  const ruleLists = useQueries({
    queries: ruleAgents.map((id) => ({ ...rulesQuery(id), staleTime: 60_000 })),
  });
  const ruleName = (inv: InvocationListItem): string | null => {
    if (!inv.rule_id) return null;
    const list = ruleLists[ruleAgents.indexOf(inv.agent_id)]?.data;
    const name = list?.find((r) => r.id === inv.rule_id)?.spec.name;
    return typeof name === "string" && name ? name : inv.rule_id.slice(0, 8);
  };

  const { hasNextPage, isFetchingNextPage, fetchNextPage } = log;
  const loadMore = useCallback(() => {
    if (hasNextPage && !isFetchingNextPage) void fetchNextPage();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);

  const total = summary.data?.total;
  const sources = Object.entries(total?.by_source ?? {})
    .sort((a, b) => b[1] - a[1])
    .map(([s]) => s);
  if (source && !sources.includes(source)) sources.push(source);
  const now = new Date();
  const today = dayText(now);
  const selectBucket = (b: InvocationBucket | null) => {
    setBucket(b ? { start: b.start, end: b.end } : null);
    refresh();
  };
  const setRangeChoice = (next: RangeChoice) => {
    setBucket(null);
    change(setRange)(next);
  };

  return (
    <section
      className={traceId ? "activity has-panel" : "activity"}
      data-layout={phone ? "phone" : "wide"}
    >
      <div className="activity-main" ref={main} hidden={phone && !!traceId}>
        <Intro id="invocations" />
        <div className="toolbar">
          <AgentSelect allowAll value={agent} onChange={change(setAgent)} />
          <label className="field inline">
            <span>Range</span>
            <select
              value={range.id}
              onChange={(e) => {
                const id = e.target.value as RangeId;
                setRangeChoice(
                  id === "custom" && !range.from
                    ? { id, from: today, to: today }
                    : { ...range, id },
                );
              }}
            >
              {RANGES.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.label}
                </option>
              ))}
            </select>
          </label>
          {range.id === "custom" ? (
            <>
              <label className="field inline">
                <span>From</span>
                <input
                  type="date"
                  value={range.from}
                  max={range.to || undefined}
                  onChange={(e) => {
                    setRangeChoice({ ...range, from: e.target.value });
                  }}
                />
              </label>
              <label className="field inline">
                <span>To</span>
                <input
                  type="date"
                  value={range.to}
                  min={range.from || undefined}
                  onChange={(e) => {
                    setRangeChoice({ ...range, to: e.target.value });
                  }}
                />
              </label>
            </>
          ) : null}
          <form
            role="search"
            onSubmit={(e) => {
              e.preventDefault();
              change(setQ)(searchText.trim());
            }}
          >
            <label className="field inline">
              <span>Search history</span>
              <input
                type="search"
                value={searchText}
                onChange={(e) => {
                  setSearchText(e.target.value);
                }}
              />
            </label>
            <button type="submit">Search</button>
          </form>
          <label className="checkbox">
            <input
              type="checkbox"
              checked={showTokens}
              onChange={(e) => {
                setShowTokens(e.target.checked);
                writeTokenColumns(e.target.checked);
              }}
            />
            Show token counts
          </label>
        </div>
        <ErrorMessage error={summary.error} />
        {summary.data ? (
          <InvocationSummary
            report={summary.data}
            selected={bucket?.start ?? null}
            onSelect={selectBucket}
          />
        ) : summary.isPending ? (
          <Loading />
        ) : null}
        <div className="activity-filters">
          <ChipGroup
            label="Source"
            term="invocation.source"
            values={sources}
            value={source}
            counts={total?.by_source}
            onChange={change(setSource)}
          />
          <ChipGroup
            label="Path"
            term="invocation.path"
            values={PATHS}
            value={path}
            counts={total?.by_path}
            onChange={change(setPath)}
          />
          <ChipGroup
            label="Result"
            term="invocation.result"
            values={STATUSES}
            value={status}
            counts={total?.by_status}
            onChange={change(setStatus)}
          />
          {bucket ? (
            <ul className="chips" aria-label="Time filter">
              <li className="chip">
                {bucketRange(bucket.start, bucket.end)}
                <button
                  type="button"
                  aria-label="Remove the time filter"
                  onClick={() => {
                    selectBucket(null);
                  }}
                >
                  ×
                </button>
              </li>
            </ul>
          ) : null}
        </div>
        {newCount > 0 ? (
          <p className="activity-new" role="status">
            <button
              type="button"
              onClick={() => {
                refresh();
                setTop((n) => n + 1);
              }}
            >
              Show {newCount === LOG_PAGE ? `${String(LOG_PAGE)}+` : newCount}{" "}
              new invocation{newCount === 1 ? "" : "s"}
            </button>
          </p>
        ) : null}
        <ErrorMessage error={log.error} />
        {log.isPending ? (
          <Loading />
        ) : items.length === 0 ? (
          log.isError ? null : (
            <EmptyState>No invocations.</EmptyState>
          )
        ) : (
          <>
            <VirtualList
              // Not the end time: a live reload keeps the list and the focus.
              key={JSON.stringify({ base, bucket, range })}
              items={items}
              rowHeight={rowHeight}
              topKey={top}
              label="Invocations"
              getKey={(inv) => inv.id}
              // After a failed page, only the button tries again.
              onNearEnd={log.isFetchNextPageError ? undefined : loadMore}
              onScroll={(top) => {
                atTop.current = top < rowHeight;
              }}
              renderRow={(inv) => {
                const time = (
                  <TraceRowLink invocationId={inv.id}>
                    {rowTime(inv.created_at, now)}
                  </TraceRowLink>
                );
                const agent = scoped ? null : (
                  <span className="activity-agent">
                    <AgentLink agentId={inv.agent_id} />
                  </span>
                );
                const source = (
                  <span className="activity-source">{sourceText(inv)}</span>
                );
                const path = (
                  <span
                    className={`badge path-badge path-${inv.path ?? "none"}`}
                  >
                    {pathText(inv, ruleName(inv))}
                  </span>
                );
                const status = (
                  <StatusChip tone={statusTone(inv.status)}>
                    {inv.status}
                  </StatusChip>
                );
                const code = (
                  <>
                    {inv.error_code ? (
                      <span className="activity-code">{inv.error_code}</span>
                    ) : null}
                    {inv.coalesced_into ? (
                      <TraceRowLink
                        invocationId={inv.coalesced_into}
                        className="activity-code"
                        title="The invocation that answered this one"
                      >
                        into {inv.coalesced_into.slice(0, 8)}
                      </TraceRowLink>
                    ) : null}
                  </>
                );
                const duration = (
                  <span className="activity-num duration" title="Duration">
                    {formatDuration(inv.started_at, inv.finished_at)}
                  </span>
                );
                const cost = (
                  <span className="activity-num cost" title={costOf(inv)[1]}>
                    {formatUsd(costOf(inv)[0])}
                  </span>
                );
                const tokens = showTokens ? (
                  <span className="activity-num tokens" title="Tokens">
                    {tokenText(inv)}
                  </span>
                ) : null;
                return (
                  <div
                    data-invocation={inv.id}
                    className={[
                      "activity-row",
                      phone ? "phone" : "",
                      inv.id === traceId ? "selected" : "",
                    ]
                      .filter(Boolean)
                      .join(" ")}
                    aria-current={inv.id === traceId ? "true" : undefined}
                    onClick={openRow}
                  >
                    {phone ? (
                      <>
                        <span className="activity-line">
                          {time}
                          {agent}
                          {status}
                          {cost}
                        </span>
                        <span className="activity-line activity-meta">
                          {source}
                          {path}
                          {code}
                          {duration}
                          {tokens}
                        </span>
                      </>
                    ) : (
                      <span className="activity-line">
                        {time}
                        {agent}
                        {source}
                        {path}
                        {status}
                        {code}
                        {duration}
                        {cost}
                        {tokens}
                      </span>
                    )}
                    <span className="activity-preview">
                      {inv.result_preview ?? inv.fallback_reason ?? ""}
                    </span>
                  </div>
                );
              }}
            />
            <p className="activity-footer">
              <span className="muted">
                {items.length} invocation{items.length === 1 ? "" : "s"} loaded
                {hasNextPage ? "" : ", the end of the list"}.
              </span>
              {hasNextPage ? (
                <button
                  type="button"
                  aria-busy={isFetchingNextPage}
                  disabled={isFetchingNextPage}
                  onClick={loadMore}
                >
                  Load more
                </button>
              ) : null}
            </p>
          </>
        )}
      </div>
      {traceId ? <TracePanel invocationId={traceId} phone={phone} /> : null}
    </section>
  );
}
