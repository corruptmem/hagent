import { queryOptions } from "@tanstack/react-query";
import { request } from "./client";

// The chat of a machine agent (TASK-210.16, docs/api.md "Chat of a machine
// agent"). The agent posts messages, steps and questions; each operator
// message goes into the inbox of the agent. Its own module, so that the
// machine chat does not share a file with other work.

/** The turn of an agent message: the inbox item that started it. */
export interface MachineTurn {
  trace_id: string | null;
  item_id: string | null;
  cause: string;
  cause_text: string;
  started_at: string | null;
  ended_at: string | null;
  cost_usd: number | null;
  model_calls: number | null;
}

export interface MachineChoice {
  id: string;
  label: string;
}

/** A message of the agent or of the operator. The agent text is model
 * text. */
export interface MachineMessageEntry {
  type: "message";
  cursor: string;
  id: string;
  role: "agent" | "operator";
  kind: string;
  text: string;
  created_at: string;
  /** Agent messages. */
  state?: "draft" | "final" | "cut";
  title?: string | null;
  choices?: MachineChoice[] | null;
  question?: {
    state: "open" | "answered" | "expired" | "withdrawn";
    answer: { choice?: MachineChoice; text?: string | null } | null;
  } | null;
  pin?: { id: string; open: boolean } | null;
  turn?: MachineTurn;
  /** Operator messages. */
  chips?: { key: string; label: string; value_label: string }[];
  failed?: boolean;
}

export interface MachineStepEntry {
  type: "step";
  cursor: string;
  id: string;
  text: string;
  at: string;
  turn: MachineTurn;
}

export interface MachineDividerEntry {
  type: "divider";
  cause: string;
  cause_text: string;
  at: string;
  item_id: string;
}

export type MachineEntry =
  MachineMessageEntry | MachineStepEntry | MachineDividerEntry;

export interface MachineChatPage {
  agent_id: string;
  entries: MachineEntry[];
  next_cursor: string | null;
}

const base = (id: string) => `api/agents/${encodeURIComponent(id)}`;

/** Entries of the newest page. */
export const PAGE = 100;

export const machineChatApi = {
  page: (agentId: string, before?: string) =>
    request<MachineChatPage>(
      "GET",
      `${base(agentId)}/machine/chat?limit=${String(PAGE)}${
        before ? `&before=${encodeURIComponent(before)}` : ""
      }`,
    ),
  send: (agentId: string, text: string) =>
    request<{ invocation_id: string; item_id: string | null }>(
      "POST",
      `${base(agentId)}/chat/messages`,
      { text },
    ),
  answer: (agentId: string, messageId: string, choice: string) =>
    request<MachineMessageEntry>(
      "POST",
      `${base(agentId)}/machine/messages/${encodeURIComponent(messageId)}/answer`,
      { choice },
    ),
};

export const machineChatKeys = {
  all: ["machine-chat"] as const,
  agent: (agentId: string) => ["machine-chat", agentId] as const,
};

export const machineChatQuery = (agentId: string) =>
  queryOptions({
    queryKey: machineChatKeys.agent(agentId),
    queryFn: () => machineChatApi.page(agentId),
  });
