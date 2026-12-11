import { queryOptions } from "@tanstack/react-query";
import { messageModelBody, request, type MessageModel } from "./client";

// The pins of code agents (TASK-158, docs/api.md "Pins"). A code agent pins
// a chat message that needs a response from the operator. The operator
// replies to it, replies and unpins it, or unpins it. Its own module, so
// that the pin screens do not share a file with other work.

/** One reply of the operator to a pin. */
export interface PinReply {
  invocation_id: string;
  /** The HA user of the reply, or null. */
  user_id: string | null;
  text: string;
  at: string;
}

/** One pin. The title and the message are text of the agent. */
export interface Pin {
  id: string;
  agent_id: string;
  /** `post-<id>` or `turn-<turn ID>`: the pinned chat message. */
  message_id: string;
  title: string;
  pinned_at: string;
  open: boolean;
  /** The agent sent the message as a critical notice (TASK-210.22). An
   * older app does not send the field. */
  critical?: boolean;
  /** What the pin asks of the operator (TASK-210.26). An older app does not
   * send `kind`, `state` and `question`. */
  kind?: "notice" | "question" | "request";
  /** The state of the question or of the harness request. */
  state?: string | null;
  question?: {
    choices: { id: string; label: string }[];
    expires_at: string | null;
  } | null;
  unpinned_at: string | null;
  /** `agent`, `operator` or the HA user ID. */
  unpinned_by: string | null;
  /** Null when the message is not there any more. */
  message: { text: string; at: string | null; turn_id: number | null } | null;
  reply_count: number;
  replies: PinReply[];
  /** Only in `GET api/pins`. */
  agent_name?: string;
}

const agentPath = (id: string) => `api/agents/${encodeURIComponent(id)}`;

export const pinsApi = {
  /** The open pins of all agents, newest first. */
  open: () => request<{ pins: Pin[] }>("GET", "api/pins"),
  agent: (agentId: string, state: "open" | "all" = "open") =>
    request<{ agent_id: string; pins: Pin[] }>(
      "GET",
      `${agentPath(agentId)}/pins?state=${state}`,
    ),
  reply: (
    agentId: string,
    pinId: string,
    text: string,
    unpin: boolean,
    choice?: MessageModel | null,
  ) =>
    request<{ invocation_id: string; pin: Pin }>(
      "POST",
      `${agentPath(agentId)}/pins/${encodeURIComponent(pinId)}/reply`,
      { text, unpin, ...messageModelBody(choice) },
    ),
  unpin: (agentId: string, pinId: string) =>
    request<Pin>(
      "POST",
      `${agentPath(agentId)}/pins/${encodeURIComponent(pinId)}/unpin`,
    ),
};

export const pinKeys = {
  all: ["pins"] as const,
  open: ["pins", "open"] as const,
  agent: (agentId: string) => ["pins", "agent", agentId] as const,
  history: (agentId: string) => ["pins", "agent", agentId, "all"] as const,
};

export const openPinsQuery = () =>
  queryOptions({ queryKey: pinKeys.open, queryFn: pinsApi.open });

export const agentPinsQuery = (agentId: string) =>
  queryOptions({
    queryKey: pinKeys.agent(agentId),
    queryFn: () => pinsApi.agent(agentId),
  });

/** The number of open pins of each agent. */
export function pinCounts(pins: Pin[] | undefined): Map<string, number> {
  const counts = new Map<string, number>();
  for (const pin of pins ?? []) {
    counts.set(pin.agent_id, (counts.get(pin.agent_id) ?? 0) + 1);
  }
  return counts;
}
