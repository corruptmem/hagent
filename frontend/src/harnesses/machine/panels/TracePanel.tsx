/**
 * The turns of the agent and the timeline of one turn (TASK-210.27). The app
 * applies the search and the filters to all turns. The change events of the
 * chat reload the list; the trace of the open turn loads again only when the
 * row of its turn changes. A turn that the operator picked stays open until
 * they pick another one or close it, also when it leaves the list.
 */
import {
  keepPreviousData,
  useInfiniteQuery,
  useQuery,
} from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import {
  machineChatApi,
  machineChatKeys,
  type MachineTurnRow,
  type TurnFilters,
} from "../../../api/machineChat";
import { getMachineTrace, machineTraceKey } from "../../../api/machineTrace";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { EmptyState, Icon, Loading } from "../../../components/ui";
import { formatDuration } from "../../../screens/inspect/activity";
import {
  chatTime,
  formatCount,
  formatUsd,
} from "../../../screens/inspect/format";
import { TraceTimeline } from "../TraceTimeline";
import { useMachineNav } from "../nav";
import type { PanelProps } from "./registry";

/** The first page is short: the timeline is below it. */
const FIRST = 8;
const MORE = 50;
const MAX_QUERY = 200;

type Day = "today" | "yesterday" | "week" | "month";

const DAYS: Record<Day, { label: string; from: number; to: number | null }> = {
  today: { label: "Today", from: 0, to: null },
  yesterday: { label: "Yesterday", from: 1, to: 0 },
  week: { label: "Last 7 days", from: 6, to: null },
  month: { label: "Last 30 days", from: 29, to: null },
};

const TYPES: { value: TurnFilters["type"]; label: string }[] = [
  { value: "", label: "All types" },
  { value: "message", label: "Messages" },
  { value: "trigger", label: "Triggers" },
  { value: "schedule", label: "Schedules" },
  { value: "error", label: "Errors" },
];

/** The local midnight of `days` days ago. */
function midnight(days: number): string {
  const now = new Date();
  return new Date(
    now.getFullYear(),
    now.getMonth(),
    now.getDate() - days,
  ).toISOString();
}

function olderText(older: number | null | undefined, day: Day): string {
  if (!older) return "Older turns";
  const when =
    day === "today" || day === "yesterday"
      ? ` ${DAYS[day].label.toLowerCase()}`
      : "";
  return `${formatCount(older)} older turn${older === 1 ? "" : "s"}${when}`;
}

export default function TracePanel({ agentId }: PanelProps) {
  const { trace } = useMachineNav();
  const [text, setText] = useState("");
  const [q, setQ] = useState("");
  const [type, setType] = useState<TurnFilters["type"]>("");
  const [day, setDay] = useState<Day>("today");
  // The choice of the operator after the turn that the chat opened. The ID
  // is null when they closed the turn.
  const [picked, setPicked] = useState<{
    from: string | null;
    id: string | null;
  } | null>(null);
  const [auto, setAuto] = useState<string | null>(null);

  useEffect(() => {
    const timer = setTimeout(() => {
      setQ(text.trim());
    }, 300);
    return () => {
      clearTimeout(timer);
    };
  }, [text]);

  const { from, to } = DAYS[day];
  const filters: TurnFilters = {
    type,
    q,
    since: midnight(from),
    until: to === null ? null : midnight(to),
  };
  const list = useInfiniteQuery({
    queryKey: machineChatKeys.turns(agentId, filters),
    queryFn: ({ pageParam, signal }) =>
      machineChatApi.turns(
        agentId,
        filters,
        pageParam ? MORE : FIRST,
        pageParam || undefined,
        signal,
      ),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
  });
  const turns = (list.data?.pages ?? []).flatMap((p) => p.turns);
  const last = list.data?.pages.at(-1);

  // The first turn opens by itself, and stays open when a new turn comes.
  const first = turns[0]?.trace_id ?? null;
  const chosen = picked?.from === trace ? picked : null;
  if (first !== null && !turns.some((t) => t.trace_id === auto)) setAuto(first);
  const selected = chosen ? chosen.id : (trace ?? auto);
  const inList = turns.find((t) => t.trace_id === selected) ?? null;
  // The open turn can be outside the list: the chat opened it, the filters
  // hide it, or new turns pushed it out.
  const single = useQuery({
    queryKey: machineChatKeys.turn(agentId, selected ?? ""),
    queryFn: ({ signal }) =>
      machineChatApi.turn(agentId, selected ?? "", signal),
    enabled: selected !== null && inList === null && !list.isPending,
  });
  const version = versionOf(inList ?? single.data ?? null);
  const detail = useQuery({
    queryKey: machineTraceKey(agentId, selected ?? ""),
    queryFn: async ({ signal }) => ({
      version,
      trace: await getMachineTrace(agentId, selected ?? "", signal),
    }),
    enabled:
      selected !== null &&
      !list.isPending &&
      (version !== "" || single.isError),
    gcTime: 60_000,
  });
  // Load the trace again when its turn has new data, one load at a time. A
  // load that failed waits for the next change.
  const tried = useRef("");
  const { refetch } = detail;
  const stale =
    version !== "" && !detail.isFetching && detail.data !== undefined
      ? detail.data.version !== version
      : false;
  useEffect(() => {
    const load = `${selected ?? ""} ${version}`;
    if (!stale || tried.current === load) return;
    tried.current = load;
    void refetch();
  }, [stale, selected, version, refetch]);
  const hidden =
    inList === null && selected !== null
      ? (single.data ?? detail.data?.trace.turn ?? null)
      : null;
  const shown = hidden ? [hidden, ...turns] : turns;

  const marked = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (trace !== null) marked.current?.scrollIntoView({ block: "nearest" });
  }, [trace, list.isPending]);

  return (
    <div className="machine-trace">
      <div className="machine-trace-find" role="search">
        <Icon name="search" size={14} />
        <input
          type="search"
          aria-label="Find a turn"
          placeholder="Find a turn: text, tool, entity, error"
          maxLength={MAX_QUERY}
          value={text}
          onChange={(e) => {
            setText(e.target.value);
          }}
        />
        <select
          aria-label="Type"
          value={type}
          onChange={(e) => {
            setType(e.target.value as TurnFilters["type"]);
          }}
        >
          {TYPES.map((t) => (
            <option key={t.value} value={t.value}>
              {t.label}
            </option>
          ))}
        </select>
        <select
          aria-label="Day"
          value={day}
          onChange={(e) => {
            setDay(e.target.value as Day);
          }}
        >
          {Object.entries(DAYS).map(([value, d]) => (
            <option key={value} value={value}>
              {d.label}
            </option>
          ))}
        </select>
      </div>
      <ErrorMessage error={list.error} />
      {list.isPending ? <Loading /> : null}
      {list.data && turns.length === 0 && !list.hasNextPage ? (
        <EmptyState
          action={
            day === "today" || day === "yesterday" ? (
              <button
                type="button"
                onClick={() => {
                  setDay("week");
                }}
              >
                Look at the last 7 days
              </button>
            ) : undefined
          }
        >
          No turn matches.
        </EmptyState>
      ) : null}
      {shown.length > 0 ? (
        <ul className="machine-turns" aria-label="Turns">
          {shown.map((turn) => (
            <li key={turn.trace_id}>
              <button
                type="button"
                ref={turn.trace_id === selected ? marked : undefined}
                aria-current={turn.trace_id === selected ? "true" : undefined}
                aria-expanded={turn.trace_id === selected}
                onClick={() => {
                  setPicked({
                    from: trace,
                    id: turn.trace_id === selected ? null : turn.trace_id,
                  });
                }}
              >
                <TurnRow turn={turn} />
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      {last?.searched_to ? (
        <p className="meta machine-searched" role="status">
          {`Searched back to ${chatTime(last.searched_to)}.`}
        </p>
      ) : null}
      {list.hasNextPage ? (
        <button
          type="button"
          className="link machine-older"
          disabled={list.isFetchingNextPage}
          onClick={() => {
            void list.fetchNextPage();
          }}
        >
          {list.isFetchingNextPage ? "Loading…" : olderText(last?.older, day)}
          <Icon name="down" size={12} />
        </button>
      ) : null}
      {selected !== null ? (
        <>
          <ErrorMessage error={detail.error} />
          {detail.isLoading ? <Loading /> : null}
          {detail.data ? (
            <TraceTimeline key={selected} trace={detail.data.trace} />
          ) : null}
        </>
      ) : null}
    </div>
  );
}

/** A text that changes when the trace of the turn has new data. */
function versionOf(turn: MachineTurnRow | null): string {
  return turn === null
    ? ""
    : [
        turn.state,
        turn.ended_at,
        turn.spans,
        turn.model_calls,
        turn.ha_calls,
        turn.errors,
      ].join(" ");
}

function TurnRow({ turn }: { turn: MachineTurnRow }) {
  const errors = turn.errors + (turn.reported_errors ?? 0);
  const facts = [
    turn.removed ? "removed" : null,
    turn.ended_at ? formatDuration(turn.started_at, turn.ended_at) : null,
    turn.cost_usd === null ? null : formatUsd(turn.cost_usd),
  ].filter(Boolean);
  return (
    <>
      <time dateTime={turn.started_at ?? undefined}>
        {turn.started_at ? chatTime(turn.started_at) : "–"}
      </time>
      <span className="machine-turn-cause">
        {nameText(turn.cause_text)}
        {turn.text ? (
          <span className="meta">{` · ${nameText(turn.text)}`}</span>
        ) : null}
      </span>
      {errors > 0 ? (
        <span className="machine-turn-errors">
          {`${formatCount(errors)} error${errors === 1 ? "" : "s"}`}
        </span>
      ) : null}
      <span className="machine-turn-facts">{facts.join(" · ")}</span>
    </>
  );
}
