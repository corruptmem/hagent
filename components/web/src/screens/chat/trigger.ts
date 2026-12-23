import { duration } from "../inspect/reviewText";

/** The spec of a time or event trigger (docs/api.md, "Triggers"). */
export interface TriggerBlock {
  cron?: string;
  every_seconds?: number;
  at?: string;
}

/** The schedule of a time trigger: the spec text and a plain reading. */
export function scheduleText(
  t: TriggerBlock,
): { spec: string; plain: string | null } | null {
  if (t.cron) return { spec: `cron = ${t.cron}`, plain: null };
  if (typeof t.every_seconds === "number")
    return {
      spec: `every_seconds = ${String(t.every_seconds)}`,
      plain: `every ${duration(t.every_seconds)}`,
    };
  if (t.at) return { spec: `at = ${t.at}`, plain: "once" };
  return null;
}
