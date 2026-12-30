/**
 * The text of a row of the /subscriptions panel (TASK-210.28).
 */
import type {
  MachineSubscription,
  PeerSource,
  WebhookSource,
} from "../../api/machinePermissions";
import { formatDate } from "../../components/dateTime";
import { scheduleText } from "../../screens/chat/trigger";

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
    const when = scheduleText(t);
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

/** The time of an event, with its day when it is a day or more from now. */
function when(at: string): string {
  const date = new Date(at);
  return Math.abs(Date.now() - date.getTime()) < 86_400_000
    ? formatDate(date, "clock")
    : `${formatDate(date, "dayMonth")} ${formatDate(date, "clock")}`;
}

/** The last line: the last wake, the count and the next run. */
export function lastLine(item: MachineSubscription, on: boolean): string {
  if (!on) return "Paused until you turn it on";
  const parts: string[] = [];
  parts.push(item.last_at ? `last ${when(item.last_at)}` : "never woke it");
  if (item.count_24h > 0) parts.push(`${String(item.count_24h)} in 24 h`);
  if (item.next_due_at) parts.push(`next ${when(item.next_due_at)}`);
  return parts.join(" · ");
}

/** The wakes of a peer or a webhook row in the last 24 hours: the last one
 * and the count. The app reads only that window, so an older wake shows as
 * none. */
function wakes(source: { last_at: string | null; count_24h: number }): string {
  if (!source.last_at) return "none in 24 h";
  return `last ${when(source.last_at)} · ${String(source.count_24h)} in 24 h`;
}

/** Why a peer cannot send now (the codes of the peer rules). */
const PEER_STATES: Record<string, string> = {
  peer_not_allowed: "Cannot send: its send list does not name this agent",
  peer_not_found: "Cannot send: the agent no longer exists",
  peer_sub_agent: "Cannot send: it is a sub-agent",
  peer_off: "Cannot send: an agent is off",
  tool_off: "Cannot send: its peer tools are off",
};

/** The kind line, the name and the last line of a peer row. */
export function peerText(
  peer: PeerSource,
  delivery: "a2a" | "inbox",
): { kind: string; text: string; last: string; ok: boolean } {
  const ok = peer.state === "ok";
  return {
    kind:
      delivery === "a2a"
        ? "Peer message · A2A on the a2a port"
        : "Peer message · inbox item",
    text: peer.name ?? "Deleted agent",
    last: ok
      ? wakes(peer)
      : (PEER_STATES[peer.state] ?? `Cannot send: ${peer.state}`),
    ok,
  };
}

/** The kind line, the name and the last line of a webhook row. */
export function webhookText(hook: WebhookSource): {
  kind: string;
  text: string;
  last: string;
  ok: boolean;
} {
  const ok = hook.state === "active";
  const last =
    hook.state === "active"
      ? wakes(hook)
      : hook.state === "refused"
        ? "Off: you turned it off in /status"
        : "Waits for your opt-in in /status";
  return {
    kind: `Webhook · ${hook.methods.join(", ")} ${hook.path}`,
    text: hook.title ?? hook.name,
    last,
    ok,
  };
}
