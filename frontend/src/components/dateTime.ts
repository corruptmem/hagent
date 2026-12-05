/**
 * The one date and time formatter of the UI (TASK-73).
 *
 * Each screen formats a date or a clock time with `formatDate`. The
 * browser locale selects the order of the parts and the clock: a locale
 * with a 24-hour clock (for example en-GB or de-DE) shows "14:05:09", a
 * locale with a 12-hour clock shows "2:05:09 PM". Clock times show seconds
 * (TASK-112). The one exception is the style `clock`: a 24-hour "HH:MM"
 * with no seconds, for the chat and the traces (TASK-162).
 */

const STYLES = {
  /** "30 Nov 2026, 14:05:09". */
  dateTime: {
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  },
  /** "30 Nov 2026". */
  date: { day: "numeric", month: "short", year: "numeric" },
  /** "14:05:09". */
  time: { hour: "2-digit", minute: "2-digit", second: "2-digit" },
  /** "14:05:09". */
  timeSeconds: { hour: "2-digit", minute: "2-digit", second: "2-digit" },
  /** "14:05" and "09:30" in every locale: the clock times of the chat and
   * the traces (TASK-162). */
  clock: { hour: "2-digit", minute: "2-digit", hourCycle: "h23" },
  /** "30 Nov". */
  dayMonth: { day: "numeric", month: "short" },
  /** "Mon, 30 Nov 2026". */
  weekdayDate: {
    weekday: "short",
    day: "numeric",
    month: "short",
    year: "numeric",
  },
  /** "Mon, 30 Nov 2026, 14:05:09". */
  readable: {
    weekday: "short",
    day: "numeric",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  },
  /** "Monday, 30 November 2026". */
  longDate: { weekday: "long", day: "numeric", month: "long", year: "numeric" },
} satisfies Record<string, Intl.DateTimeFormatOptions>;

export type DateStyle = keyof typeof STYLES;

const formats = new Map<DateStyle, Intl.DateTimeFormat>();

/** A time as local text in the browser locale. */
export function formatDate(
  value: string | number | Date,
  style: DateStyle = "dateTime",
): string {
  let format = formats.get(style);
  if (!format) {
    format = new Intl.DateTimeFormat(undefined, STYLES[style]);
    formats.set(style, format);
  }
  return format.format(value instanceof Date ? value : new Date(value));
}
