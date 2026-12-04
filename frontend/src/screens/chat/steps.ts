import type { TranscriptPart, TurnModel } from "../../api/transcript";
import { groupPhrase, toolName, type ToolGroup } from "../../toolNames";

// The steps of a turn between two texts, as one summary line (TASK-104).
// The UI builds the line from the parts alone: no model writes it, and it
// never goes into the recorded history or the API.

/** One item of a turn: a text of the model, or a run of steps. */
export type TurnItem =
  | { kind: "text"; part: TranscriptPart }
  | { kind: "steps"; key: number; parts: TranscriptPart[] };

/** The summary of a run of steps. */
export interface StepSummary {
  /** For example "Searched for 1 pattern, ran 1 shell command". */
  line: string;
  /** The tool calls and background results that did not end ok. */
  failed: number;
  /** True while a tool call of the run runs. */
  running: boolean;
  /** The models of the run other than the model of the turn. */
  otherModels: string[];
}

const FAILED = new Set(["failed", "denied", "interrupted"]);

/** The meter purpose of the calls of a turn itself. */
export const TURN_PURPOSE = "code_turn";

/** The meter purpose of the side calls of a step, by tool. */
const TOOL_PURPOSE: Record<string, string> = {
  delegate_task: "code_sub_agent",
  run_workflow: "code_sub_agent",
  advisor: "code_advisor",
  smart_search: "code_smart_search",
};

function purposeOf(part: TranscriptPart): string | null {
  switch (part.kind) {
    case "tool_call":
    case "background_result":
      return TOOL_PURPOSE[part.tool] ?? null;
    case "compaction":
      return part.source === "summary" ? "code_compaction" : null;
    case "note":
      return part.name === "cache_compaction" ? "code_compaction" : null;
    default:
      return null;
  }
}

/**
 * The model that a `delegate_task` call picks from the model menu
 * (TASK-123), as the meter names it, or null. A menu key is
 * `<provider>/<model>`; the meter names the model without the provider.
 */
function chosenModel(part: TranscriptPart): string | null {
  if (part.kind !== "tool_call" || part.tool !== "delegate_task") return null;
  let args: unknown;
  try {
    args = JSON.parse(part.arguments);
  } catch {
    return null;
  }
  if (typeof args !== "object" || args === null) return null;
  const key = (args as Record<string, unknown>).model;
  if (typeof key !== "string") return null;
  const slash = key.indexOf("/");
  return slash < 0 ? key : key.slice(slash + 1);
}

/**
 * The model of a step when it is not the model of the turn, or null.
 *
 * - A response part has the model of its response. It compares with the
 *   model of the turn (`turnModel`), the model of most response parts.
 * - A step that makes its own calls (a sub-agent, the advisor, a
 *   compaction) takes the model of its purpose in `models`. It compares
 *   with the model of the turn calls in `models`: both names come from
 *   the meter, not from the provider.
 * - A sub-agent call that picks a model of the menu (TASK-123) takes that
 *   model, so that each call shows its own model.
 */
export function stepModel(
  part: TranscriptPart,
  turnModel: string | null | undefined,
  models: TurnModel[] = [],
): string | null {
  const purpose = purposeOf(part);
  const main = models.find((m) => m.purpose === TURN_PURPOSE)?.model;
  const chosen = chosenModel(part);
  if (chosen) return chosen !== (main ?? turnModel) ? chosen : null;
  if (purpose) {
    // Only one model of the purpose names the model of this step. With
    // more (TASK-123: a sub-agent picks a model), the step cannot tell.
    const sides = new Set(
      models.filter((m) => m.purpose === purpose).map((m) => m.model),
    );
    const [side] = sides;
    if (sides.size === 1 && side && side !== main) return side;
    if (sides.size > 1) return null;
  }
  const model = "model" in part ? part.model : null;
  return model && model !== turnModel ? model : null;
}

/**
 * Split the parts of a turn into texts and runs of steps. A text of the
 * model ends a run. The key of a run is the index of its first part, so
 * that a poll keeps its open state.
 */
export function turnItems(parts: TranscriptPart[]): TurnItem[] {
  const items: TurnItem[] = [];
  let run: TranscriptPart[] = [];
  const close = () => {
    const first = run[0];
    if (first) items.push({ kind: "steps", key: first.index, parts: run });
    run = [];
  };
  for (const part of parts) {
    if (part.kind === "text") {
      close();
      items.push({ kind: "text", part });
    } else {
      run.push(part);
    }
  }
  close();
  return items;
}

function plural(count: number, one: string, many: string): string {
  return count === 1 ? one : many.replace("{n}", String(count));
}

/** The note phrases that have their own words. */
const NOTE_PHRASES: Record<string, [string, string]> = {
  refusal_recovery: ["recovered from a refusal", "recovered from {n} refusals"],
  cache_compaction: [
    "compacted before the cache expired",
    "compacted before the cache expired {n} times",
  ],
  goal_write_failed: [
    "could not save the goal",
    "could not save the goal {n} times",
  ],
};

/**
 * The summary line of a run of steps. The counts come in the order of the
 * first step of each kind.
 */
export function summarize(
  parts: TranscriptPart[],
  turnModel: string | null | undefined,
  models: TurnModel[] = [],
): StepSummary {
  const counts = new Map<string, number>();
  const phrases = new Map<string, (n: number) => string>();
  const count = (key: string, phrase: (n: number) => string) => {
    counts.set(key, (counts.get(key) ?? 0) + 1);
    if (!phrases.has(key)) phrases.set(key, phrase);
  };
  let failed = 0;
  let running = false;
  let thinking = 0;
  let prompt = false;
  const otherModels: string[] = [];
  for (const part of parts) {
    const model = stepModel(part, turnModel, models);
    if (model && !otherModels.includes(model)) otherModels.push(model);
    switch (part.kind) {
      case "tool_call": {
        const group: ToolGroup = toolName(part.tool).group;
        count(`tool:${group}`, (n) => groupPhrase(group, n));
        if (FAILED.has(part.status)) failed += 1;
        if (part.status === "running") running = true;
        break;
      }
      case "background_result":
        count("background", (n) =>
          plural(n, "got 1 background result", "got {n} background results"),
        );
        if (part.failed) failed += 1;
        break;
      case "compaction":
        count("compaction", (n) =>
          plural(n, "compacted the context", "compacted the context {n} times"),
        );
        break;
      case "note": {
        const words = NOTE_PHRASES[part.name] ?? ["1 note", "{n} notes"];
        count(`note:${words[0]}`, (n) => plural(n, words[0], words[1]));
        break;
      }
      case "thinking":
        thinking += 1;
        break;
      case "prompt":
        prompt = true;
        break;
      case "text":
      case "other":
        break;
    }
  }
  const said = [...counts].map(([key, n]) => phrases.get(key)?.(n) ?? "");
  let line = said.join(", ");
  if (!line) line = thinking > 0 ? "thought" : prompt ? "prompt" : "steps";
  return {
    line: line.charAt(0).toUpperCase() + line.slice(1),
    failed,
    running,
    otherModels,
  };
}
