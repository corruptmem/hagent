import type { ChatMessage, ChatToolCall } from "../../api/types";

/** The tool that sends a message to a peer agent (task-55). */
export const PEER_SEND = "peer.send";

export interface SentMessage {
  seq: number;
  to: string;
  text: string;
  ok: boolean;
  errorCode: string | null;
}

function record(value: unknown): Record<string, unknown> {
  return typeof value === "object" && value !== null
    ? (value as Record<string, unknown>)
    : {};
}

/** The receiver name from the stored tool result, if the result has it. */
function receiverName(result: string): string | null {
  try {
    const parsed = record(JSON.parse(result));
    const data = "data" in parsed ? record(parsed.data) : parsed;
    const name = record(data.to).name;
    return typeof name === "string" ? name : null;
  } catch {
    return null;
  }
}

/** The peer messages that the tool calls of one invocation sent. */
export function sentMessages(calls: ChatToolCall[]): SentMessage[] {
  return calls
    .filter((c) => c.tool === PEER_SEND)
    .map((c) => {
      const args = record(c.arguments);
      const to = typeof args.to === "string" ? args.to : "";
      return {
        seq: c.seq,
        to: (c.ok ? receiverName(c.result) : null) ?? to,
        text: typeof args.text === "string" ? args.text : "",
        ok: c.ok,
        errorCode: c.error_code,
      };
    });
}

/**
 * The title of a message from a peer agent: the sender and the first
 * line of the text. Null for any other invocation.
 */
export function peerTitle(message: ChatMessage): string | null {
  if (message.source !== "peer" || !message.peer) return null;
  const sender = message.peer.agent_name ?? message.peer.agent_id ?? "a peer";
  const first = (message.text ?? "").split("\n", 1)[0]?.trim() ?? "";
  return first ? `From ${sender}: ${first}` : `From ${sender}`;
}
