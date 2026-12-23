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

/** The local days of the range, oldest first, as YYYY-MM-DD. */
export function rangeDays(days: number, now = new Date()): string[] {
  const out: string[] = [];
  for (let i = days - 1; i >= 0; i -= 1) {
    const d = new Date(now.getTime() - i * DAY_MS);
    out.push(d.toISOString().slice(0, 10));
  }
  return out;
}
