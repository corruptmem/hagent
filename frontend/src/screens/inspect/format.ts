import { useQuery } from "@tanstack/react-query";
import { agentsQuery, haUsersQuery } from "../../api/queries";
import { formatDate } from "../../components/dateTime";

/** A map from agent ID to agent name. Deleted agents show their ID. */
export function useAgentNames(): (id: string | null) => string {
  const agents = useQuery(agentsQuery());
  const names = new Map((agents.data ?? []).map((a) => [a.id, a.name]));
  return (id) => (id === null ? "none" : (names.get(id) ?? id.slice(0, 8)));
}

/**
 * A map from HA user ID to the name of the HA user. A user that HA does not
 * list shows its ID, so an answer of an automation user (TASK-144) is
 * always visible.
 */
export function useHaUserNames(): (id: string | null) => string {
  const users = useQuery(haUsersQuery());
  const names = new Map((users.data?.users ?? []).map((u) => [u.id, u.name]));
  return (id) => (id === null ? "no user" : (names.get(id) ?? id));
}

/** A US dollar amount as text. Small amounts keep their precision. */
export function formatUsd(value: number): string {
  if (value === 0) return "$0";
  // No exponent: "1.0e-7" is not an amount for a reader.
  if (value > 0 && value < 0.000001) return "<$0.000001";
  if (Math.abs(value) < 0.01) return `$${value.toPrecision(2)}`;
  return `$${value.toFixed(2)}`;
}

/** A rate from 0 to 1 as a percentage, or "–". */
export function formatRate(value: number | null | undefined): string {
  return value === null || value === undefined
    ? "–"
    : `${String(Math.round(value * 100))}%`;
}

/** An ISO time as local text, or "–". */
export function when(value: string | null | undefined): string {
  return value ? formatDate(value) : "–";
}

/** A past ISO time as a short relative text, for example "5 min ago". */
export function ago(value: string, now: number = Date.now()): string {
  const seconds = Math.max(0, (now - new Date(value).getTime()) / 1000);
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${String(Math.floor(seconds / 60))} min ago`;
  if (seconds < 86400) return `${String(Math.floor(seconds / 3600))} h ago`;
  if (seconds < 86400 * 30)
    return `${String(Math.floor(seconds / 86400))} d ago`;
  return formatDate(value, "date");
}

/** The local time of day of an ISO time, with seconds, for example
 * "14:05:09" (TASK-112). The inspect screens use it. */
export function clockTime(value: string): string {
  return formatDate(value, "time");
}

/** The local midnight of a time, in ms. */
function dayStart(value: number): number {
  const d = new Date(value);
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}

const WEEKDAY = new Intl.DateTimeFormat("en-GB", { weekday: "short" });
const DAY_MONTH = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
});

/**
 * A time of the chat (TASK-162): a 24-hour "HH:MM" with no seconds. A time
 * on another local day than `ref` also names its day: "Mon 09:15" within
 * a week of `ref`, else "1 Dec 09:15". `ref` is now by default.
 */
export function chatTime(
  value: string,
  ref: string | number | Date = Date.now(),
): string {
  const at = Date.parse(value);
  const clock = formatDate(value, "clock");
  if (Number.isNaN(at)) return clock;
  const refMs = ref instanceof Date ? ref.getTime() : new Date(ref).getTime();
  if (Number.isNaN(refMs)) return clock;
  const days = Math.round((dayStart(refMs) - dayStart(at)) / 86_400_000);
  if (days === 0) return clock;
  if (Math.abs(days) < 7) return `${WEEKDAY.format(at)} ${clock}`;
  return `${DAY_MONTH.format(at)} ${clock}`;
}

/** Whether two ISO times fall in the same minute. */
export function sameMinute(a: string, b: string): boolean {
  return (
    Math.floor(Date.parse(a) / 60_000) === Math.floor(Date.parse(b) / 60_000)
  );
}

/** The local calendar day of an ISO time, as a key. */
export function localDay(value: string): string {
  const d = new Date(value);
  return `${String(d.getFullYear())}-${String(d.getMonth() + 1)}-${String(d.getDate())}`;
}

/**
 * The local calendar day of an ISO time as a label: "Today",
 * "Yesterday", or the date, for example "Mon, 16 Nov 2026".
 */
export function dayLabel(value: string, now: Date = new Date()): string {
  const day = localDay(value);
  if (day === localDay(now.toISOString())) return "Today";
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (day === localDay(yesterday.toISOString())) return "Yesterday";
  return formatDate(value, "weekdayDate");
}

/** A count with thousands separators, for example "12,345". */
export function formatCount(value: number): string {
  return value.toLocaleString("en-US");
}

/** A token count in short form, for example "5.5M" or "12k". */
export function formatTokens(value: number): string {
  const abs = Math.abs(value);
  if (abs >= 1e6) return `${String(Number((value / 1e6).toPrecision(3)))}M`;
  if (abs >= 1e4) return `${String(Math.round(value / 1e3))}k`;
  return formatCount(value);
}

/** A rate in USD per million tokens, for example "$2.5/M". */
export function formatPerMillion(value: number): string {
  return `$${String(Number(value.toPrecision(4)))}/M`;
}
