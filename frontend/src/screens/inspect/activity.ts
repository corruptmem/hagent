/**
 * Pure helpers of the invocation activity log: time ranges, buckets and
 * row text. The screen is `Invocations.tsx`.
 */

/** Timing of the activity log. Tests can shorten it. */
export const timing = {
  /** The shortest time between two loads of the summary after events. */
  summaryMs: 10_000,
};

export type RangeId = "24h" | "7d" | "30d" | "custom";

export interface RangeChoice {
  id: RangeId;
  /** Local dates (YYYY-MM-DD) of a custom range. Both days are included. */
  from: string;
  to: string;
}

const HOUR = 3_600_000;
const DAY = 24 * HOUR;

export const RANGES: { id: RangeId; label: string; ms?: number }[] = [
  { id: "24h", label: "Last 24 hours", ms: DAY },
  { id: "7d", label: "Last 7 days", ms: 7 * DAY },
  { id: "30d", label: "Last 30 days", ms: 30 * DAY },
  { id: "custom", label: "Custom dates" },
];

export interface Span {
  since: string;
  until: string;
  bucket: "hour" | "day";
  /** The length of a preset range. A custom range has none. */
  rangeMs?: number;
}

/** Local midnight at the start of a YYYY-MM-DD date. */
export function localDay(date: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
  if (!match) return null;
  const [, y, m, d] = match;
  return new Date(Number(y), Number(m) - 1, Number(d));
}

/** A date as YYYY-MM-DD in local time. */
export function dayText(date: Date): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${String(date.getFullYear())}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/**
 * The time range of a choice at `now`. A range of up to 2 days has hour
 * buckets; a longer range has day buckets. A custom range that is not
 * complete falls back to the last 24 hours.
 */
export function rangeSpan(choice: RangeChoice, now: Date): Span {
  const preset = RANGES.find((r) => r.id === choice.id && r.ms);
  if (preset?.ms) {
    return {
      since: new Date(now.getTime() - preset.ms).toISOString(),
      until: now.toISOString(),
      bucket: preset.ms <= 2 * DAY ? "hour" : "day",
      rangeMs: preset.ms,
    };
  }
  const from = localDay(choice.from);
  const to = localDay(choice.to);
  if (!from || !to || to < from) {
    return rangeSpan({ ...choice, id: "24h" }, now);
  }
  const end = new Date(to.getFullYear(), to.getMonth(), to.getDate() + 1);
  // The summary takes at most 366 days.
  const start =
    end.getTime() - from.getTime() > 366 * DAY
      ? new Date(end.getTime() - 366 * DAY)
      : from;
  return {
    since: start.toISOString(),
    until: end.toISOString(),
    bucket: end.getTime() - start.getTime() <= 2 * DAY ? "hour" : "day",
  };
}

/** The time between two ISO times as short text, or "–". */
export function formatDuration(
  start: string | null,
  end: string | null,
): string {
  if (!start || !end) return "–";
  const ms = new Date(end).getTime() - new Date(start).getTime();
  if (!Number.isFinite(ms) || ms < 0) return "–";
  if (ms < 1000) return `${String(Math.round(ms))} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  const minutes = Math.floor(ms / 60_000);
  const seconds = Math.round((ms % 60_000) / 1000);
  return `${String(minutes)} min ${String(seconds)} s`;
}

/** The time of a row: the clock time today, else the date and time. */
export function rowTime(iso: string, now: Date): string {
  const at = new Date(iso);
  const time = at.toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
  if (dayText(at) === dayText(now)) return time;
  const day = at.toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
  });
  return `${day} ${time}`;
}

/** The label of a bucket: its hour or its date. */
export function bucketLabel(start: string, bucket: "hour" | "day"): string {
  const at = new Date(start);
  return bucket === "hour"
    ? at.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })
    : at.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

/** The label of a bucket filter, for example "21 Nov 10:00 to 11:00". */
export function bucketRange(start: string, end: string): string {
  const from = new Date(start);
  const to = new Date(end);
  const day = (d: Date) =>
    d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
  const time = (d: Date) =>
    d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  return dayText(from) === dayText(to)
    ? `${day(from)} ${time(from)} to ${time(to)}`
    : `${day(from)} ${time(from)} to ${day(to)} ${time(to)}`;
}
