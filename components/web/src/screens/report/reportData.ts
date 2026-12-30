// The data helpers of the Report tab (TASK-161).

export const DAY_MS = 24 * 60 * 60 * 1000;

/** The count of runs that failed or were cut. */
export function problemCount(byStatus: Record<string, number | undefined>) {
  return Object.entries(byStatus)
    .filter(
      ([status]) =>
        status !== "ok" && status !== "running" && status !== "queued",
    )
    .reduce((sum, [, n]) => sum + (n ?? 0), 0);
}

/**
 * The days of the range, oldest first, as YYYY-MM-DD. `since` is the first
 * budget day of the cost answer: the app counts in its own time zone, so the
 * clock of the browser does not name the days.
 */
export function rangeDays(days: number, since: string): string[] {
  // Days of a calendar, counted in UTC, where each day has 24 hours.
  const first = Date.parse(`${since.slice(0, 10)}T00:00:00Z`);
  return Array.from({ length: days }, (_, i) =>
    new Date(first + i * DAY_MS).toISOString().slice(0, 10),
  );
}
