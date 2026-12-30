/**
 * The turns of the agent and the timeline of one turn (TASK-210.27). The app
 * applies the search and the filters to all turns. The change events of the
 * chat reload the list; the trace of the open turn loads again only when the
 * row of its turn changes. A turn that the operator picked stays open until
 * they pick another one or close it, also when it leaves the list.
 *
 * The calls without a trace show as one row for each hour, "Outside a turn",
 * between the turns (TASK-252). The ID of such a row starts with
 * `OUTSIDE_PREFIX`: it is no trace ID.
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
  type MachineOutsideHour,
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
import { OutsideHour } from "../OutsideHour";
import { OUTSIDE_PREFIX, outsideFacts } from "../outsideHours";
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
  const hours = hoursShown(
    list.data?.pages[0]?.outside ?? [],
    turns,
    list.hasNextPage,
    type === "" && q === "",
  );
  const openHour = selected?.startsWith(OUTSIDE_PREFIX)
    ? (hours.find((h) => OUTSIDE_PREFIX + h.hour === selected) ?? null)
    : null;
  const traceId = selected?.startsWith(OUTSIDE_PREFIX) ? null : selected;
  const inList = turns.find((t) => t.trace_id === traceId) ?? null;
  // The open turn can be outside the list: the chat opened it, the filters
  // hide it, or new turns pushed it out.
  const single = useQuery({
    queryKey: machineChatKeys.turn(agentId, traceId ?? ""),
    queryFn: ({ signal }) =>
      machineChatApi.turn(agentId, traceId ?? "", signal),
    enabled: traceId !== null && inList === null && !list.isPending,
  });
  const version = versionOf(inList ?? single.data ?? null);
  const detail = useQuery({
    queryKey: machineTraceKey(agentId, traceId ?? ""),
    queryFn: async ({ signal }) => ({
      version,
      trace: await getMachineTrace(agentId, traceId ?? "", signal),
    }),
    enabled:
      traceId !== null && !list.isPending && (version !== "" || single.isError),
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
    const load = `${traceId ?? ""} ${version}`;
    if (!stale || tried.current === load) return;
    tried.current = load;
    void refetch();
  }, [stale, traceId, version, refetch]);
  const hidden =
    inList === null && traceId !== null
      ? (single.data ?? detail.data?.trace.turn ?? null)
      : null;
  const shown = merge(hidden ? [hidden, ...turns] : turns, hours);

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
      {list.data &&
      turns.length === 0 &&
      hours.length === 0 &&
      !list.hasNextPage ? (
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
          {shown.map((entry) => {
            const id =
              "hour" in entry ? OUTSIDE_PREFIX + entry.hour : entry.trace_id;
            return (
              <li key={id}>
                <button
                  type="button"
                  ref={id === selected ? marked : undefined}
                  aria-current={id === selected ? "true" : undefined}
                  aria-expanded={id === selected}
                  onClick={() => {
                    setPicked({ from: trace, id: id === selected ? null : id });
                  }}
                >
                  {"hour" in entry ? (
                    <HourRow hour={entry} />
                  ) : (
                    <TurnRow turn={entry} />
                  )}
                </button>
              </li>
            );
          })}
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
      {openHour ? (
        <OutsideHour key={openHour.hour} agentId={agentId} hour={openHour} />
      ) : null}
      {traceId !== null ? (
        <>
          <ErrorMessage error={detail.error} />
          {detail.isLoading ? <Loading /> : null}
          {detail.data ? (
            <TraceTimeline key={traceId} trace={detail.data.trace} />
          ) : null}
        </>
      ) : null}
    </div>
  );
}

/**
 * The hours outside a turn that the list shows. A search or a type filter
 * hides them: they have no text and no type. While older turns can come, an
 * hour older than the last turn waits: else a next page would put turns
 * above it.
 */
function hoursShown(
  outside: MachineOutsideHour[],
  turns: MachineTurnRow[],
  more: boolean,
  unfiltered: boolean,
): MachineOutsideHour[] {
  if (!unfiltered) return [];
  const oldest = turns.at(-1)?.started_at ?? null;
  return outside.filter((h) => {
    if (h.model_calls === 0 && h.ha_calls === 0) return false;
    if (!more) return true;
    return oldest !== null && Date.parse(endOf(h)) >= Date.parse(oldest);
  });
}

/** The end of an hour: a turn of that hour sorts below it. */
function endOf(hour: MachineOutsideHour): string {
  return new Date(Date.parse(hour.hour) + 3_600_000 - 1).toISOString();
}

/** The turns and the hours, newest first. An hour sorts by its end. */
function merge(
  turns: MachineTurnRow[],
  hours: MachineOutsideHour[],
): (MachineTurnRow | MachineOutsideHour)[] {
  const out: (MachineTurnRow | MachineOutsideHour)[] = [];
  let next = 0;
  for (const turn of turns) {
    const at = turn.started_at ? Date.parse(turn.started_at) : -Infinity;
    for (let hour = hours[next]; hour; hour = hours[next]) {
      if (Date.parse(endOf(hour)) < at) break;
      out.push(hour);
      next += 1;
    }
    out.push(turn);
  }
  return [...out, ...hours.slice(next)];
}

function HourRow({ hour }: { hour: MachineOutsideHour }) {
  return (
    <>
      <time dateTime={hour.hour}>{chatTime(hour.hour)}</time>
      <span className="machine-turn-cause">Outside a turn</span>
      <span className="machine-turn-facts">{outsideFacts(hour)}</span>
    </>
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
    turn.stopped ? (turn.stop_confirmed ? "stopped" : "stop asked") : null,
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
