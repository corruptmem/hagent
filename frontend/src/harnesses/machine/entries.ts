import { useInfiniteQuery } from "@tanstack/react-query";
import {
  machineChatApi,
  machineChatKeys,
  type MachineDividerEntry,
  type MachineEntry,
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
  | {
      type: "wake";
      key: string;
      entry: MachineDividerEntry;
      /** The cost of its turn from the records of the app, or null. */
      cost: number | null;
    }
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

export function blocksOf(entries: MachineEntry[]): Block[] {
  const out: Block[] = [];
  const last = new Map<string, Extract<Block, { type: "turn" }>>();
  for (const entry of entries) {
    if (entry.type === "divider") {
      out.push({ type: "wake", key: entryKey(entry), entry, cost: null });
      continue;
    }
    if (entry.type === "message" && entry.role === "operator") {
      out.push({ type: "operator", key: entry.id, entry });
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
    const before = key ? last.get(key) : undefined;
    if (before) before.last = false;
    if (key) last.set(key, block);
    out.push(block);
  }
  for (const block of out) {
    if (block.type !== "wake") continue;
    const turn = out.find(
      (b) => b.type === "turn" && b.turn?.item_id === block.entry.item_id,
    );
    if (turn?.type === "turn") block.cost = turn.turn?.cost_usd ?? null;
  }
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
    if (entry.type === "message" && entry.role === "operator")
      return entry.item_state === "leased"
        ? "working"
        : entry.item_state === "queued"
          ? "waiting"
          : null;
    // A draft shows its own mark.
    if (entry.type === "message" && entry.state === "draft") return null;
    const turn = entry.turn;
    return turn?.item_id && turn.started_at && !turn.ended_at
      ? "working"
      : null;
  }
  return null;
}
