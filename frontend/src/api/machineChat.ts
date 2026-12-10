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
    /** `choice` is the ID of the chosen choice (design-machine 5.7.1):
     * look up its label in `choices`. */
    answer: {
      choice?: string;
      text?: string | null;
      user_id?: string | null;
      at?: string;
    } | null;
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

/** The entities and the domains of a part of an access. */
export interface AccessTargets {
  entities: string[];
  domains: string[];
}

/** The HA access of a harness request (design-machine section 5.10). */
export interface HaAccess {
  level: "read" | "control";
  read: AccessTargets;
  control: AccessTargets;
  services: string[];
}

/** The part of a request that the operator did not grant. `level` is the
 * requested level when the operator lowered it, else null. */
export interface HaRest extends Omit<HaAccess, "level"> {
  level: HaAccess["level"] | null;
}

/** What an approval changes in the definition now. */
export interface RequestGrant {
  base_version: number;
  level_from: string;
  level_to: string;
  scope_add: AccessTargets;
  inputs_add: string[];
  services_add: string[];
  services_to: string[];
  /** The services list now limits a control that had no limit. */
  services_narrowed: boolean;
  /** A rise to control with no services list: no limit on the services. */
  services_unlimited: boolean;
  newly_controllable: string[];
  /** The scope targets of the rise: `all`, `areas`, `domains` and more. */
  newly_controllable_targets: Record<string, string[] | boolean>;
}

/** Why the app cannot approve now. */
export interface GrantProblem {
  code: string;
  message: string;
}

/** The answer of a dry run: the grant, or why there is none. */
export interface GrantPreview {
  grant: RequestGrant | null;
  grant_problem: GrantProblem | null;
}

/** A harness request: the agent asks for more HA access (TASK-210.17). */
export interface HarnessRequest {
  id: string;
  kind: string;
  state:
    | "open"
    | "approved"
    | "partially_approved"
    | "denied"
    | "expired"
    | "withdrawn";
  /** Text of the agent. */
  reason: string;
  ha: HaAccess;
  message_id: string;
  created_at: string;
  expires_at: string;
  decision: {
    by: string;
    at: string;
    note: string | null;
    version: number | null;
    /** Null for a denied or expired request. */
    granted: HaAccess | null;
    not_granted: HaRest | null;
  } | null;
  entities: { entity_id: string; name: string | null; known: boolean | null }[];
  grant: RequestGrant | null;
  /** Why the app cannot approve the whole request now. */
  grant_problem: GrantProblem | null;
}

export interface MachineRequestEntry extends HarnessRequest {
  type: "request";
  cursor: string;
  turn: MachineTurn;
}

export interface RequestApproval {
  note?: string;
  subset?: HaAccess;
  /** The version of the grant that the operator saw. */
  base_version: number;
}

export type MachineEntry =
  | MachineMessageEntry
  | MachineStepEntry
  | MachineDividerEntry
  | MachineRequestEntry;

export interface MachineChatPage {
  agent_id: string;
  entries: MachineEntry[];
  next_cursor: string | null;
}

/** A cause that stops the model calls of the agent (TASK-210.36). */
export interface MachineProblem {
  code: string;
  message: string;
  /** The time of the last refused call. */
  since: string | null;
  /** The time at which the problem ends with no action. */
  until: string | null;
}

export interface MachineProblems {
  problems: MachineProblem[];
  /** The inbox items that the agent did not end. */
  waiting: number;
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
  problems: (agentId: string) =>
    request<MachineProblems>("GET", `${base(agentId)}/machine/problems`),
  openRequests: async (agentId: string) =>
    (
      await request<{ requests: HarnessRequest[] }>(
        "GET",
        `${base(agentId)}/machine/requests?state=open`,
      )
    ).requests,
  /** The grant of an approval now. It saves nothing. */
  previewGrant: (agentId: string, requestId: string, subset: HaAccess) =>
    request<GrantPreview>(
      "POST",
      `${base(agentId)}/machine/requests/${encodeURIComponent(requestId)}/approve`,
      { subset, dry_run: true },
    ),
  approve: (agentId: string, requestId: string, body: RequestApproval) =>
    request<HarnessRequest>(
      "POST",
      `${base(agentId)}/machine/requests/${encodeURIComponent(requestId)}/approve`,
      body,
    ),
  deny: (agentId: string, requestId: string, body: { note?: string }) =>
    request<HarnessRequest>(
      "POST",
      `${base(agentId)}/machine/requests/${encodeURIComponent(requestId)}/deny`,
      body,
    ),
};

export const machineChatKeys = {
  all: ["machine-chat"] as const,
  agent: (agentId: string) => ["machine-chat", agentId] as const,
  /** Below the key of the agent: a `machine_chat` event reloads them. */
  requests: (agentId: string) => ["machine-chat", agentId, "requests"] as const,
  problems: (agentId: string) => ["machine-chat", agentId, "problems"] as const,
  grant: (agentId: string, requestId: string, subset: string) =>
    ["machine-chat", agentId, "grant", requestId, subset] as const,
};
