import {
  infiniteQueryOptions,
  keepPreviousData,
  queryOptions,
  type Query,
} from "@tanstack/react-query";
import { request } from "./client";
import type { BudgetWait } from "./types";

// The conversation of a code agent as a transcript (TASK-72, docs/api.md
// "Conversation of a code agent"). Its own module, so that the chat screen
// of a code agent does not share a file with other work.

/** What woke a turn. */
export type TranscriptSource =
  | {
      kind: "chat";
      text: string | null;
      at: string | null;
      invocation_id: string | null;
      /** The pin that the message replies to (TASK-158). */
      reply_to?: ReplyRef;
      /** The model choice of the message (TASK-161), if any. */
      model?: {
        provider: string;
        model: string;
        reasoning_effort: string | null;
      };
    }
  | {
      /** One fire of a conversation trigger (TASK-160). */
      kind: "trigger";
      data: unknown;
    }
  | {
      kind: "error" | "invalid_result";
      fingerprint: string | null;
      count: number | null;
      first_at: string | null;
      last_at: string | null;
      source: string | null;
      case: string | null;
      validation_errors: unknown;
      invocation_ids: string[];
    }
  | {
      kind: "attention";
      text: string | null;
      count: number | null;
      last_at: string | null;
      invocation_ids: string[];
    }
  | {
      /** A warning that the code logged (TASK-82.4), merged by fingerprint. */
      kind: "warning";
      fingerprint: string | null;
      text: string | null;
      count: number | null;
      first_at: string | null;
      last_at: string | null;
      invocation_ids: string[];
    }
  | ReasonSource
  | { kind: "agent_toml"; events: TranscriptUpdate[] }
  | { kind: "dropped"; count: number };

/** A wake reason with its data as in "Show the wake state". */
export interface ReasonSource {
  kind: "schedule" | "commit_reminder" | "resume";
  data: unknown;
  /** The request text of a commit reminder in the prompt (TASK-162). */
  prompt?: string;
}

/** The pin of a reply of the operator (TASK-158). Agent text. */
export interface ReplyRef {
  pin_id: string | null;
  message_id: string | null;
  title: string | null;
  /** The start of the pinned message. */
  quote: string | null;
  /** The time of the pinned message (TASK-161). Absent before. */
  at?: string | null;
  /** True when the reply closed the pin, or the pin was closed already. */
  unpinned?: boolean;
}

/** A chat message that the agent posted with `self.pin` (TASK-158). */
export interface TurnPost {
  message_id: string;
  text: string;
  at: string;
}

/** One change of an apply of agent.toml as fields (TASK-162). */
export interface UpdateItem {
  /** `added`, `set`, `changed`, `removed`, `turned on` or `turned off`. */
  op: string;
  /** `trigger`, `output`, `device`, `input` or `setting` (TASK-82.2). */
  kind: string;
  name: string;
  detail?: string;
  /** `time` or `event`, for a trigger. */
  trigger_type?: string;
  /** The watched entities of an event trigger. */
  entity_ids?: string[];
}

/** One agent.toml update entry of the prompt of a turn. */
export interface TranscriptUpdate {
  id: number;
  kind: string;
  at: string;
  lines: string[];
  error: string | null;
  /** The changes as fields. An event from before TASK-162 has none. */
  items?: UpdateItem[];
  /** The notes of the file: lines with no item (TASK-162). */
  notes?: string[];
  /** The commit of the applied tree. */
  commit?: string;
}

/** The fields that a list cuts. Each has `<field>_cut` and `<field>_size`. */
interface Cut {
  text_cut?: boolean;
  text_size?: number;
  arguments_cut?: boolean;
  arguments_size?: number;
  result_cut?: boolean;
  result_size?: number;
  /** The end of a cut result (TASK-185): the exit code of a command. */
  result_end?: string;
}

export type ToolStatus =
  | "ok"
  | "failed"
  | "denied"
  | "interrupted"
  | "retried"
  | "background"
  | "running"
  | "no_result";

/** One part of a turn. */
export type TranscriptPart = Cut & {
  index: number;
  /** The time of the response of the part, or the start of a running
   * call (TASK-161). Absent for a turn stored before. */
  at?: string | null;
  /** The time of the result of a tool call (TASK-161). */
  ended_at?: string | null;
} & (
    | { kind: "prompt"; name: string; text: string }
    | { kind: "note"; name: string; text: string }
    | {
        kind: "thinking";
        hidden: boolean;
        text: string;
        /** The model of the response (TASK-104). */
        model?: string | null;
      }
    | { kind: "text"; final: boolean; text: string; model?: string | null }
    | {
        kind: "tool_call";
        tool_call_id: string;
        tool: string;
        category: "tool" | "sub_agent" | "workflow" | "code";
        arguments: string;
        status: ToolStatus;
        result: string | null;
        model?: string | null;
      }
    | {
        kind: "background_result";
        tool_call_id: string;
        tool: string;
        failed: boolean;
        text: string;
      }
    | {
        kind: "compaction";
        source: "summary" | "provider" | "reset";
        text: string;
      }
    | { kind: "other"; name: string; text: string }
  );

export type TurnHistory = "ok" | "empty" | "missing" | "unreadable";

/** The sum of the provider calls of a turn (TASK-71). */
export interface TurnCost {
  cost_usd: number;
  model_calls: number;
  input_tokens: number;
  output_tokens: number;
}

/** The provider calls of a turn for one purpose and model (TASK-104). */
export interface TurnModel {
  purpose: string | null;
  model: string;
  calls: number;
  cost_usd: number;
}

/** How full the context of a turn was before its newest model request. */
export interface ContextReading {
  used_tokens: number;
  /** The effective limit: the automatic compaction starts here. */
  limit_tokens: number;
  /** `used_tokens` / `limit_tokens`: 1 is the compaction point. */
  fraction: number;
  /** False when the window is the fallback: the share is an estimate. */
  resolved: boolean;
}

/** One conversation turn. */
export interface TranscriptTurn {
  /** The turn ID: one counter for all code agents. Links and traces use it. */
  id: number;
  /**
   * The number of the turn within its agent (TASK-119): 1, 2, 3. Null for
   * a turn that an older release stored.
   */
  number?: number | null;
  /** The run in the step store, and the invocation ID of the turn. */
  run_id: string;
  /** Null when the turn made no provider call. */
  cost?: TurnCost | null;
  /** The model of most parts of the turn (TASK-104). */
  model?: string | null;
  /** The provider calls of the turn by purpose and model (TASK-104). */
  models?: TurnModel[];
  started_at: string;
  ended_at: string | null;
  reasons: string[];
  status: "running" | "ok" | "failed" | "interrupted";
  reloaded: boolean;
  error: string | null;
  /** The provider request ID of the error that ended the turn (TASK-91). */
  request_id?: string | null;
  reply: string | null;
  /** The message ID of the reply (`turn-<id>`) for a pin (TASK-158). */
  reply_message_id?: string | null;
  /** The chat messages that the turn posted with `self.pin`. */
  posts?: TurnPost[];
  /** The length of the full reply, and true when `reply` is cut. */
  reply_size?: number | null;
  reply_cut?: boolean;
  sources: TranscriptSource[];
  history: TurnHistory;
  start_lost: boolean;
  /** The newest context reading of the turn (TASK-121), or null. */
  context?: ContextReading | null;
  parts: TranscriptPart[];
  /**
   * True when the parts are in the brief form (TASK-185): the step texts
   * are short. `transcriptFullTurnQuery` loads the turn with the texts of
   * the full list.
   */
  parts_brief?: boolean;
}

/** A chat message that waits for a turn. */
export interface PendingChat {
  invocation_id: string | null;
  text: string | null;
  at: string | null;
  /** The spent daily budget that blocks the message (TASK-199). */
  budget?: BudgetWait | null;
}

/** One page of turns, oldest first. */
export interface Conversation {
  agent_id: string;
  running: boolean;
  pending_chat: PendingChat[];
  turns: TranscriptTurn[];
  /**
   * The chat messages of the agent with no turn (handler code, migrated
   * questions) in the time span of the page, oldest first (TASK-158).
   */
  posts?: TurnPost[];
  next_before: number | null;
  /** The turn after which the current conversation starts (TASK-88). */
  conversation_start: number | null;
  /** True when the two newest turns failed with a provider refusal. */
  new_conversation_hint: boolean;
}

/** One done criterion of the goal (TASK-100). */
export interface GoalCriterion {
  id: string;
  text: string;
  /** The quote of the operator instructions that the criterion serves. */
  cites: string;
}

/** One verdict of the goal verifier. */
export interface GoalVerdict {
  at: string;
  turn: number;
  accepted: boolean;
  faithful: boolean;
  summary: string;
  criteria: { id: string; met: boolean; reason: string }[];
}

export type GoalStatus = "active" | "stale" | "done" | "escalated";

/** The goal of a code agent, as `.hagent/goal.json` holds it. */
export interface AgentGoal {
  text: string;
  criteria: GoalCriterion[];
  status: GoalStatus;
  set_at: string;
  idle_turns: number;
  /**
   * The open plan steps that wait for time or outside data, with the time
   * and the turn of the first mark. The file calls a plan step a
   * "milestone". The plan view reads the waits from the plan route.
   */
  waits?: { milestone: string; reason: string; at: string; turn: number }[];
  /** The blocker that the agent reported (TASK-118), until progress. */
  blocked?: { reason: string; at: string; turn: number } | null;
  verdicts: GoalVerdict[];
  history: { at: string; turn: number; event: string; detail: string }[];
  /** Why the app escalated the goal to the operator (TASK-109). */
  escalation_reason?: string;
  /** The goal is escalated: it waits for the operator. */
  needs_operator?: boolean;
}

/** `GET api/agents/{id}/conversation/goal`. */
export interface GoalView {
  agent_id: string;
  enabled: boolean;
  stall_turns: number;
  goal: AgentGoal | null;
  /** The per-agent number of each turn ID that the goal names (TASK-119). */
  turn_numbers?: Record<string, number>;
}

/** The wait mark of an open plan step. */
export interface PlanStepWait {
  reason: string;
  at: string;
  turn: number;
}

/** One plan step: one item of the plan of the agent. */
export interface PlanStep {
  id: string;
  content: string;
  status: string;
  wait: PlanStepWait | null;
}

/** A finished plan step of the plan archive (TASK-170). */
export interface ArchivedPlanStep {
  id: string;
  content: string;
  status: string;
  archived_at: string;
  turn: number | null;
}

/** `GET api/agents/{id}/conversation/plan` (TASK-166). */
export interface PlanView {
  agent_id: string;
  /** The planning capability is on (always, since TASK-82.1). */
  enabled: boolean;
  steps: PlanStep[];
  /** The count of plan steps of each status, `total`, and `archived`. */
  progress: Record<string, number>;
  /** The archived plan steps, newest first: only with `archived=1`. */
  archived?: ArchivedPlanStep[];
  /** The per-agent number of each turn ID of a wait. */
  turn_numbers?: Record<string, number>;
}

/** The label of a turn in the chat: its per-agent number, else its ID. */
export function turnLabel(turn: {
  id: number;
  number?: number | null;
}): string {
  return String(turn.number ?? turn.id);
}

/** The goal query version of the newest turn: its ID and its status. */
export function turnVersion(
  turn: { id: number; status: string } | undefined,
): string {
  return turn ? `${String(turn.id)}-${turn.status}` : "none";
}

/** The per-agent number of a turn that the goal or the plan names, else its ID. */
export function goalTurn(view: GoalView | PlanView, id: number): string {
  return String(view.turn_numbers?.[String(id)] ?? id);
}

const base = (id: string) => `api/agents/${id}/conversation`;

export const transcriptApi = {
  // The chat loads each page in the brief form (TASK-185).
  page: (id: string, before?: number) =>
    request<Conversation>(
      "GET",
      before == null
        ? `${base(id)}?parts=brief`
        : `${base(id)}?parts=brief&before=${String(before)}`,
    ),
  turn: (id: string, turn: number) =>
    request<TranscriptTurn>("GET", `${base(id)}/turns/${String(turn)}`),
  goal: (id: string) => request<GoalView>("GET", `${base(id)}/goal`),
  plan: (id: string, archived = false) =>
    request<PlanView>(
      "GET",
      archived ? `${base(id)}/plan?archived=1` : `${base(id)}/plan`,
    ),
  resumeGoal: (id: string) =>
    request<{ agent_id: string; resumed_at: string }>(
      "POST",
      `${base(id)}/goal/resume`,
    ),
  part: (id: string, turn: number, index: number) =>
    request<{ turn_id: number; part: TranscriptPart }>(
      "GET",
      `${base(id)}/turns/${String(turn)}/parts/${String(index)}`,
    ),
};

// Not under "inspect": the invocation events of the agent code do not
// change the conversation. The code_wakes events and the poll refetch it.
export const transcriptKeys = {
  all: ["conversation"] as const,
  head: (id: string) => ["conversation", id, "head"] as const,
  goal: (id: string, version: string) =>
    ["conversation", id, "goal", version] as const,
  plan: (id: string, version: string, archived = false) =>
    ["conversation", id, "plan", version, archived] as const,
  turn: (id: string, turn: number) =>
    ["conversation", id, "turn", turn] as const,
  full: (id: string, turn: number, version: string) =>
    ["conversation-full", id, turn, version] as const,
  older: (id: string, start: number) =>
    ["conversation-older", id, start] as const,
  part: (id: string, turn: number, index: number, version: string) =>
    ["conversation-part", id, turn, index, version] as const,
};

/**
 * The cache time of a whole part and of a full turn (ms). Each can hold up
 * to 1,000,000 characters, so a closed step does not keep it for the
 * 30 minutes of the default (`src/queryDefaults.ts`, TASK-185).
 */
export const LARGE_GC_MS = 2 * 60_000;

/** The poll interval while a turn runs or a message waits (ms). */
export const POLL_MS = 2500;

/** True while the page can still change on its own. */
export function live(data: Conversation | undefined): boolean {
  if (!data) return false;
  return (
    data.running ||
    data.pending_chat.length > 0 ||
    data.turns.some((t) => t.status === "running")
  );
}

/** The ID of the running turn of the page, or null. */
export function runningTurn(data: Conversation | undefined): number | null {
  return data?.turns.find((t) => t.status === "running")?.id ?? null;
}

/**
 * The newest page of turns. The change events of the wake service
 * (`code_wakes`: a turn started or ended) refetch it. While a turn runs,
 * the page does not poll: `transcriptTurnQuery` polls that turn only, so
 * that the app does not read the history of each turn of the page every
 * 2.5 s. The page polls while a message waits and no turn runs.
 */
export const transcriptHeadQuery = (id: string, extraPoll = false) =>
  queryOptions({
    queryKey: transcriptKeys.head(id),
    queryFn: () => transcriptApi.page(id),
    refetchInterval: (query: Query<Conversation>) =>
      extraPoll ||
      (live(query.state.data) && runningTurn(query.state.data) == null)
        ? POLL_MS
        : false,
  });

/**
 * The running turn. A poll every 2.5 s shows each step as the step store
 * saves it. The poll stops when the turn ends.
 */
export const transcriptTurnQuery = (id: string, turn: number) =>
  queryOptions({
    queryKey: transcriptKeys.turn(id, turn),
    queryFn: () => transcriptApi.turn(id, turn),
    gcTime: LARGE_GC_MS,
    refetchInterval: (query: Query<TranscriptTurn>) =>
      query.state.data == null || query.state.data.status === "running"
        ? POLL_MS
        : false,
  });

/**
 * The turn with the texts of the full list, for the open steps of a turn
 * in the brief form (TASK-185). An ended turn never changes, so its key
 * holds its end and the query never goes stale.
 */
export const transcriptFullTurnQuery = (id: string, turn: TranscriptTurn) =>
  queryOptions({
    queryKey: transcriptKeys.full(
      id,
      turn.id,
      `${turn.status}:${turn.ended_at ?? ""}`,
    ),
    queryFn: () => transcriptApi.turn(id, turn.id),
    staleTime: turn.status === "running" ? 0 : Infinity,
    gcTime: LARGE_GC_MS,
  });

/**
 * The goal of the agent. `version` names the newest turn and its status,
 * so the goal loads again when a turn ends.
 */
export const transcriptGoalQuery = (id: string, version: string) =>
  queryOptions({
    queryKey: transcriptKeys.goal(id, version),
    queryFn: () => transcriptApi.goal(id),
    // Keep the last goal on screen while the next version loads, so the
    // Goal tab does not blank on each turn start and end.
    placeholderData: keepPreviousData,
  });

/**
 * The plan of the agent (TASK-166). `version` names the newest turn and
 * its status, so the plan loads again when a turn ends.
 */
export const transcriptPlanQuery = (
  id: string,
  version: string,
  archived = false,
) =>
  queryOptions({
    queryKey: transcriptKeys.plan(id, version, archived),
    queryFn: () => transcriptApi.plan(id, archived),
    placeholderData: keepPreviousData,
  });

/** The older pages, from the turn `start` back. They load once. */
export const transcriptOlderQuery = (id: string, start: number) =>
  infiniteQueryOptions({
    queryKey: transcriptKeys.older(id, start),
    queryFn: ({ pageParam }) => transcriptApi.page(id, pageParam),
    initialPageParam: start,
    getNextPageParam: (last: Conversation) => last.next_before ?? undefined,
    staleTime: Infinity,
  });

/**
 * The version of a part in the key of its full form. A part of an ended
 * turn never changes, so its version is the end time. A part of a running
 * turn can change (a result comes) or a compaction can move another part
 * to its index: its version is its identity and the sizes of its texts,
 * so that each change gives a new key.
 */
export function partVersion(
  turn: TranscriptTurn,
  part: TranscriptPart,
): string {
  if (turn.status !== "running" && turn.ended_at)
    return `ended:${turn.ended_at}`;
  return JSON.stringify([
    "running",
    part.kind,
    "tool_call_id" in part ? part.tool_call_id : null,
    "status" in part ? part.status : null,
    part.text_size ?? null,
    part.arguments_size ?? null,
    part.result_size ?? null,
  ]);
}

/**
 * True when `loaded` is the same part as `part`: the same kind, the same
 * call, and the same full length of its text.
 */
export function samePart(loaded: TranscriptPart, part: TranscriptPart) {
  if (loaded.kind !== part.kind) return false;
  if (
    loaded.text_size != null &&
    part.text_size != null &&
    loaded.text_size !== part.text_size
  )
    return false;
  const id = (p: TranscriptPart) => ("tool_call_id" in p ? p.tool_call_id : "");
  return id(loaded) === id(part);
}

/** One part in full. Only a part of an ended turn stays fresh. */
export const transcriptPartQuery = (
  id: string,
  turn: TranscriptTurn,
  part: TranscriptPart,
) =>
  queryOptions({
    queryKey: transcriptKeys.part(
      id,
      turn.id,
      part.index,
      partVersion(turn, part),
    ),
    queryFn: () => transcriptApi.part(id, turn.id, part.index),
    staleTime: turn.status === "running" ? 0 : Infinity,
    gcTime: LARGE_GC_MS,
  });
