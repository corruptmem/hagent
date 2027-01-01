import { useInfiniteQuery } from "@tanstack/react-query";
import {
  machineChatApi,
  machineChatKeys,
  type MachineEntry,
  type MachineHold,
  type MachineMessageEntry,
  type MachineRequestEntry,
  type MachineStepEntry,
  type MachineTurn,
} from "../../api/machineChat";

// The entries of the machine chat and their groups (TASK-210.22).

export type TurnEntry =
  MachineMessageEntry | MachineStepEntry | MachineRequestEntry;

/** One row of the chat. */
export type Block =
  | { type: "operator"; key: string; entry: MachineMessageEntry }
  /** A message of a connected program (TASK-274). */
  | { type: "program"; key: string; entry: MachineMessageEntry }
  /** A line with the time, after a long time with no message. */
  | { type: "gap"; key: string; at: string }
  | {
      type: "turn";
      key: string;
      turn: MachineTurn | null;
      entries: TurnEntry[];
      /** False when the same turn goes on in a later row. */
      last: boolean;
    };

/** The steps that follow one another are one group. */
export type TurnPart =
  | { type: "steps"; key: string; steps: MachineStepEntry[] }
  | {
      type: "entry";
      key: string;
      entry: MachineMessageEntry | MachineRequestEntry;
    };

export function entryKey(entry: MachineEntry): string {
  return entry.type === "divider" ? `divider:${entry.item_id}` : entry.id;
}

/** The loaded pages of the chat. The chat and the panels share them. */
export function useMachinePages(agentId: string) {
  const pages = useInfiniteQuery({
    queryKey: machineChatKeys.agent(agentId),
    queryFn: ({ pageParam }) =>
      machineChatApi.page(agentId, pageParam || undefined),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  // Pages are newest first; the view shows the oldest entry at the top.
  const seen = new Set<string>();
  const entries: MachineEntry[] = [];
  for (const page of pages.data?.pages ?? []) {
    for (const entry of page.entries) {
      const key = entryKey(entry);
      if (seen.has(key)) continue;
      seen.add(key);
      entries.push(entry);
    }
  }
  entries.reverse();
  return { pages, entries };
}

function turnKey(turn: MachineTurn | null | undefined): string {
  return turn?.trace_id ?? turn?.item_id ?? "";
}

/** The time without a message after which the chat shows the time. */
const GAP_MS = 2 * 60 * 60 * 1000;

/**
 * A turn keeps the key of its row. A refresh of a full page drops the oldest
 * entry of a turn, and a new key would mount its cards again: their input and
 * the hold would go (TASK-292.41). `known` maps each entry to its key.
 */
function keepKeys(blocks: Block[], known: Map<string, string>) {
  const used = new Set<string>();
  for (const block of blocks) {
    if (block.type !== "turn") continue;
    let key =
      block.entries
        .map((e) => known.get(e.id))
        .find((k) => k !== undefined && !used.has(k)) ?? block.key;
    while (used.has(key)) key += "+";
    block.key = key;
    used.add(key);
    for (const e of block.entries) known.set(e.id, key);
  }
}

/**
 * The rows of the chat. A wake has no row: its turn names the cause. A caller
 * that draws the rows again gives the same `known` each time.
 */
export function blocksOf(
  entries: MachineEntry[],
  known = new Map<string, string>(),
): Block[] {
  const out: Block[] = [];
  let before: number | null = null;
  const last = new Map<string, Extract<Block, { type: "turn" }>>();
  for (const entry of entries) {
    if (entry.type === "divider") continue;
    const at = entry.type === "step" ? entry.at : entry.created_at;
    const time = Date.parse(at);
    if (!Number.isNaN(time)) {
      if (before !== null && time - before >= GAP_MS)
        out.push({ type: "gap", key: `gap:${entry.id}`, at });
      before = time;
    }
    if (entry.type === "message" && entry.role !== "agent") {
      out.push({ type: entry.role, key: entry.id, entry });
      continue;
    }
    const turn = entry.turn ?? null;
    const key = turnKey(turn);
    const open = out.at(-1);
    if (open?.type === "turn" && turnKey(open.turn) === key) {
      open.entries.push(entry);
      // The newest record of the turn has its end and its whole cost.
      open.turn = turn;
      continue;
    }
    const block = {
      type: "turn" as const,
      key: `turn:${entry.id}`,
      turn,
      entries: [entry],
      last: true,
    };
    const earlier = key ? last.get(key) : undefined;
    if (earlier) earlier.last = false;
    if (key) last.set(key, block);
    out.push(block);
  }
  keepKeys(out, known);
  return out;
}

export function partsOf(entries: TurnEntry[]): TurnPart[] {
  const out: TurnPart[] = [];
  for (const entry of entries) {
    if (entry.type !== "step") {
      out.push({ type: "entry", key: entry.id, entry });
      continue;
    }
    const open = out.at(-1);
    if (open?.type === "steps") open.steps.push(entry);
    else out.push({ type: "steps", key: entry.id, steps: [entry] });
  }
  return out;
}

/** True for an inbox other than `default`. An older app sends no name. */
function isNamed({ inbox }: { inbox?: string | null }): boolean {
  return Boolean(inbox) && inbox !== "default";
}

/** The inbox item of a turn, and the time at which the item came. */
export interface RunningItem {
  id: string;
  since: string;
}

/**
 * The inbox item of the turn that runs now, for the stop of the operator
 * (TASK-293.1). The agent holds more items than the one that it works on, so the
 * newest message can be one that waits. A step or a draft shows the turn that runs.
 * Before the first one, it is the oldest message that the agent has.
 */
export function runningItem(entries: MachineEntry[]): RunningItem | null {
  let oldest: RunningItem | null = null;
  for (let i = entries.length - 1; i >= 0; i -= 1) {
    const entry = entries[i];
    if (!entry || entry.type === "divider") continue;
    if (entry.type === "message" && entry.role !== "agent") {
      if (entry.item_state === "leased" && !isNamed(entry))
        oldest = { id: entry.id, since: entry.created_at };
      continue;
    }
    const turn = entry.turn;
    if (turn?.item_id && turn.started_at && !turn.ended_at && !isNamed(turn))
      return { id: turn.item_id, since: turn.started_at };
  }
  return oldest;
}

/**
 * What the agent does with the newest message: `working` while it holds
 * the inbox item, `waiting` while the item is in the inbox. Null when there
 * is nothing to wait for.
 */
export function activityOf(
  entries: MachineEntry[],
): "working" | "waiting" | null {
  for (let i = entries.length - 1; i >= 0; i -= 1) {
    const entry = entries[i];
    if (!entry || entry.type === "divider") continue;
    // The answer of a question that a service asked goes to its own inbox.
    if (entry.type === "message" && entry.role !== "agent" && isNamed(entry))
      continue;
    if (entry.type === "message" && entry.role !== "agent")
      return entry.item_state === "leased"
        ? "working"
        : entry.item_state === "queued"
          ? "waiting"
          : null;
    // A draft shows its own mark.
    if (entry.type === "message" && entry.state === "draft") return null;
    const turn = entry.turn;
    // The answer ends the work, also before the agent ended the item. Else the line
    // "Working" comes back below it for a moment (TASK-310).
    if (
      entry.type === "message" &&
      entry.in_reply_to &&
      entry.in_reply_to === turn?.item_id
    )
      return null;
    // A service of the agent works on its own inbox (TASK-266): this is no work
    // on the chat.
    if (turn && isNamed(turn)) continue;
    return turn?.item_id && turn.started_at && !turn.ended_at
      ? "working"
      : null;
  }
  return null;
}

/** What the chat says about the agent. */
export type Progress = "waiting" | MachineHold;

/**
 * What the agent does now, and since when (TASK-307). The entries say that the agent
 * has an item, also after a crash. `hold` is what the app knows about it: the
 * agent works, waits for its budget or a model, or does not respond.
 */
export function progressOf(
  entries: MachineEntry[],
  hold: MachineHold | null,
): { state: Progress | null; since: string | null } {
  const running = runningItem(entries);
  if (running && hold && hold !== "working")
    return { state: hold, since: running.since };
  const state = activityOf(entries);
  if (state !== "waiting") return { state, since: running?.since ?? null };
  const sent = entries.findLast(
    (e) => e.type === "message" && e.role !== "agent" && !isNamed(e),
  );
  return {
    state,
    since: sent?.type === "message" ? sent.created_at : null,
  };
}
