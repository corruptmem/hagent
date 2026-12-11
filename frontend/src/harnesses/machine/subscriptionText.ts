/**
 * The text of a row of the /subscriptions panel (TASK-210.28).
 */
import type { MachineSubscription } from "../../api/machinePermissions";
import { formatDate } from "../../components/dateTime";
import {
  scheduleText,
  type TriggerBlock as ChatTrigger,
} from "../../screens/chat/trigger";

const NUMBER = /^\d{1,2}$/;
const pad = (n: string) => n.padStart(2, "0");

/** A plain reading of a simple cron text, else the text itself. The cron
 * time is the time of the scheduler. */
export function cronText(cron: string): string {
  const [minute = "", hour = "", day, month, weekday] = cron
    .trim()
    .split(/\s+/);
  const daily = day === "*" && month === "*" && weekday === "*";
  if (daily && NUMBER.test(minute) && NUMBER.test(hour))
    return `Every day at ${pad(hour)}:${pad(minute)}`;
  if (daily && NUMBER.test(minute) && hour === "*")
    return `Every hour at :${pad(minute)}`;
  return `cron ${cron}`;
}

/** The kind line and the text of a trigger. */
export function describe(item: MachineSubscription): {
  kind: string;
  text: string;
} {
  const t = item.trigger;
  if (t.type === "time") {
    const when = scheduleText(t as ChatTrigger);
    return {
      kind: t.review ? "Review" : "Schedule",
      text: t.cron
        ? cronText(t.cron)
        : (when?.plain ?? when?.spec ?? "No time"),
    };
  }
  const ids = t.entity_ids ?? [];
  if (ids.length) {
    const more = ids.length > 1 ? ` and ${String(ids.length - 1)} more` : "";
    return {
      kind: "Home Assistant state",
      text: `${ids[0] ?? ""}${more} changes`,
    };
  }
  return {
    kind: "Home Assistant event",
    text: t.event_type ?? "Each event",
  };
}

function when(at: string, now = Date.now()): string {
  const date = new Date(at);
  return now - date.getTime() < 86_400_000
    ? formatDate(date, "clock")
    : `${formatDate(date, "dayMonth")} ${formatDate(date, "clock")}`;
}

/** The last line: the last wake, the count and the next run. */
export function lastLine(item: MachineSubscription, on: boolean): string {
  if (!on) return "Paused until you turn it on";
  const parts: string[] = [];
  parts.push(item.last_at ? `last ${when(item.last_at)}` : "never woke it");
  if (item.count_24h > 0) parts.push(`${String(item.count_24h)} in 24 h`);
  if (item.next_due_at) parts.push(`next ${when(item.next_due_at, 0)}`);
  return parts.join(" · ");
}
