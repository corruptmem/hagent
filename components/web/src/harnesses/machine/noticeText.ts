import type {
  MessagePerson,
  NoticeReceiver,
  NoticeState,
} from "../../api/machineChat";

export interface NoticeText {
  text: string;
  /** Somebody or everybody did not get the notice. */
  problem: boolean;
}

function names(receivers: readonly { name: string }[]): string {
  return receivers.map((r) => r.name).join(", ");
}

/** What the chat says about the notice of a message (TASK-267.4), or null.
 * `named`: the people for whom the message is (TASK-267.5). */
export function noticeText(
  notice: NoticeState | undefined,
  to: NoticeReceiver[] | "unknown" | null | undefined,
  named?: readonly MessagePerson[] | null,
): NoticeText | null {
  if (notice === undefined || notice === "none") return null;
  if (notice === "no_target")
    return named?.length
      ? {
          text: `No notice: ${names(named)} ${named.length > 1 ? "have" : "has"} notices off`,
          problem: true,
        }
      : { text: "No notice: nobody has notices on", problem: false };
  if (notice === "limited")
    return {
      text: "No notice: the agent sent too many in one hour",
      problem: true,
    };
  // An old message, or a restart during the send.
  if (to === "unknown") return null;
  if (!to) return { text: "Sending the notice…", problem: false };
  const reached = to.filter((r) => r.ok);
  const missed = to.filter((r) => !r.ok);
  const parts = [];
  if (reached.length)
    parts.push(
      `${notice === "downgraded" ? "Normal notice" : "Notice"} sent to ${names(reached)}`,
    );
  if (missed.length) parts.push(`No notice reached ${names(missed)}`);
  return {
    text: parts.join(". ") || "The notice reached nobody",
    problem: missed.length > 0 || reached.length === 0,
  };
}
