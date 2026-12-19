import type { TranscriptPart, TurnModel } from "../../api/transcript";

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

import { toolName, type ToolGroup } from "../../toolNames";

// The steps of a turn as groups (TASK-161, design board Refined-Chat): one
// group for each run of consecutive steps of one kind, with a friendly
// name, a count, a status, a duration and a few detail lines. The UI
// builds the groups from the parts alone. A thinking part and the final
// text are not steps: they do not end a group and do not count. A progress
// text and a note of the app show between the groups (TASK-162).

/** The kind of a group. Each kind has a past and a present name. */
export type StepKind =
  | "read"
  | "history"
  | "edit"
  | "test"
  | "shell"
  | "git"
  | "commit"
  | "ha_read"
  | "ha_change"
  | "output"
  | "goal"
  | "plan"
  | "context"
  | "helpers"
  | "web"
  | "pin"
  | "manage"
  | "pipeline"
  | "other";

/** The past and the present name of each kind. */
export const KIND_NAMES: Record<StepKind, [string, string]> = {
  read: ["Read code and notes", "Reading code and notes"],
  history: ["Searched history", "Searching history"],
  edit: ["Edited code", "Editing code"],
  test: ["Ran tests", "Running tests"],
  shell: ["Ran commands", "Running commands"],
  git: ["Checked the repository", "Checking the repository"],
  commit: ["Committed", "Committing"],
  ha_read: ["Read Home Assistant", "Reading Home Assistant"],
  ha_change: ["Changed Home Assistant", "Changing Home Assistant"],
  output: ["Set outputs", "Setting outputs"],
  goal: ["Worked on the goal", "Working on the goal"],
  plan: ["Updated the plan", "Updating the plan"],
  context: ["Managed the context", "Managing the context"],
  helpers: ["Asked helpers", "Asking helpers"],
  web: ["Searched the web", "Searching the web"],
  pin: ["Pinned for you", "Pinning for you"],
  manage: ["Used the management tools", "Using the management tools"],
  pipeline: ["Changed its pipeline", "Changing its pipeline"],
  other: ["Other steps", "Running a step"],
};

/** The kind of each tool group. tsc checks that each group has one. */
const GROUP_KIND: Record<ToolGroup, StepKind> = {
  read: "read",
  list: "read",
  search: "read",
  memory: "read",
  knowledge: "read",
  logs: "read",
  tools: "read",
  skill: "read",
  workspace: "read",
  history: "history",
  edit: "edit",
  shell: "shell",
  code: "shell",
  git: "git",
  commit: "commit",
  reload: "commit",
  ha_read: "ha_read",
  ha_change: "ha_change",
  // The radio store holds what the HA Bluetooth scanners hear.
  radio: "ha_read",
  output: "output",
  goal: "goal",
  plan: "plan",
  context: "context",
  model: "helpers",
  peer: "helpers",
  sub_agent: "helpers",
  workflow: "helpers",
  advisor: "helpers",
  web_search: "web",
  web_fetch: "web",
  operator: "pin",
  manage: "manage",
  self: "pipeline",
  other: "other",
};

/** A detail line of a group. `tone` picks the colour. */
export interface StepDetail {
  text: string;
  tone: "add" | "error" | "plain";
}

/** One group of consecutive steps of one kind. */
export interface StepGroup {
  /** The index of the first part: a stable key while the turn runs. */
  key: number;
  kind: StepKind;
  /** The name: past tense, or present tense while a step runs. */
  label: string;
  /** The steps of the group (tool calls, background results,
   * compactions). */
  parts: TranscriptPart[];
  /** The steps with the thinking between them, for the per-call view. A
   * thinking part is not a step: it does not count. */
  calls: TranscriptPart[];
  /** The steps of the group, without the background results. */
  count: number;
  failed: number;
  running: boolean;
  /** The time from the start of the first step to the end of the last
   * one, in seconds, or null when the parts have no times. */
  seconds: number | null;
  details: StepDetail[];
}

/**
 * The kind of a note inside the steps (TASK-162):
 * - `progress`: a text of the model before its last tool call;
 * - `judge`: a course correction of the reviewer
 *   (`trajectory_judge.feedback`);
 * - `reminder`: a reminder of the app (`system_reminders.reminder`), one
 *   note for each text with the count of its repeats;
 * - `stale`: the files that changed after the agent read them
 *   (`report_stale_files.stale_files`);
 * - `app`: another note of the app (refusal recovery, compaction before
 *   the cache expires, a failed goal write, an unknown name).
 */
export type NoteKind = "progress" | "judge" | "reminder" | "stale" | "app";

/** One note inside the steps of a turn. */
export interface StepNote {
  /** The index of the part: a stable key. */
  key: number;
  kind: NoteKind;
  /** The note name of the part, or null for a progress text. */
  name: string | null;
  text: string;
  /** How often the turn got this text (a reminder), else 1. */
  count: number;
  at: string | null;
  /** The files of a stale-file note. */
  paths: string[];
  part: TranscriptPart;
}

/** One row of the open steps: a group or a note, in time order. */
export type StepItem =
  { type: "group"; group: StepGroup } | { type: "note"; note: StepNote };

/** The summary of all steps of a turn. */
export interface StepsSummary {
  groups: StepGroup[];
  /** The groups and the notes in time order. */
  items: StepItem[];
  /** The tool calls of the turn. A background result, a compaction and a
   * note do not count. */
  steps: number;
  failed: number;
  /** The running group, if a step runs. */
  current: StepGroup | null;
}

const FAILED = new Set(["failed", "denied", "interrupted"]);

/** The exit code of a shell command that did not end with 0, or null. */
export function exitCode(result: string | null): number | null {
  if (!result) return null;
  const found = /\[exit code: (-?\d+)\]/.exec(result);
  if (!found?.[1]) return null;
  const code = Number(found[1]);
  return code === 0 ? null : code;
}

/**
 * The notice of a shell command that failed with no exit code: the
 * harness `run_command` reports a timeout and a file-size limit with a
 * notice (review nit 6). Null when the result has none.
 */
export function failureNotice(result: string | null): string | null {
  if (!result) return null;
  if (/\[Command timed out after [^\]]*\]/.test(result)) return "timed out";
  if (/\[File-size limit exceeded/.test(result)) return "file-size limit";
  return null;
}

function args(part: TranscriptPart): Record<string, unknown> | null {
  if (part.kind !== "tool_call" || part.arguments_cut) return null;
  try {
    const value: unknown = JSON.parse(part.arguments);
    return typeof value === "object" && value !== null
      ? (value as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

function text(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

/** The command of a shell call. A cut argument text still names it. */
function commandOf(part: TranscriptPart): string | null {
  if (part.kind !== "tool_call") return null;
  const command = text(args(part)?.command);
  if (command) return command;
  const found = /"command"\s*:\s*"((?:[^"\\]|\\.)*)/.exec(part.arguments);
  return found?.[1] ? found[1].replace(/\\(.)/g, "$1") : null;
}

/** The path of a file call. A cut argument text still names it. */
function pathOf(part: TranscriptPart): string | null {
  if (part.kind !== "tool_call") return null;
  const path = text(args(part)?.path);
  if (path) return path;
  const found = /"path"\s*:\s*"((?:[^"\\]|\\.)*)"/.exec(part.arguments);
  return found?.[1] ?? null;
}

const TEST_COMMAND =
  /\b(pytest|vitest|jest|unittest|npm (run )?test|mise run test|go test|cargo test)\b/;

function isTest(part: TranscriptPart): boolean {
  const command = commandOf(part);
  return command != null && TEST_COMMAND.test(command);
}

/**
 * The result of a call as far as the page gives it: the start, and the
 * end of a cut result (TASK-185), where a command writes its exit code.
 */
function resultText(part: TranscriptPart): string | null {
  if (part.kind !== "tool_call" || part.result == null) return null;
  return part.result_cut && part.result_end
    ? `${part.result}\n${part.result_end}`
    : part.result;
}

/** True when the step did not end well. */
export function stepFailed(part: TranscriptPart): boolean {
  if (part.kind === "background_result") return part.failed;
  if (part.kind !== "tool_call") return false;
  if (FAILED.has(part.status)) return true;
  const result = resultText(part);
  return (
    part.tool === "run_command" &&
    (exitCode(result) != null || failureNotice(result) != null)
  );
}

/** The kind of one step, or null when the part is not a step. */
export function stepKind(part: TranscriptPart): StepKind | null {
  switch (part.kind) {
    case "tool_call":
    case "background_result": {
      if (part.kind === "tool_call" && isTest(part)) return "test";
      return GROUP_KIND[toolName(part.tool).group];
    }
    case "compaction":
      return "context";
    case "note":
    case "text":
    case "thinking":
    case "prompt":
    case "other":
      return null;
  }
}

function lines(value: unknown): number {
  const t = text(value);
  if (!t) return 0;
  return t.replace(/\n$/, "").split("\n").length;
}

/** The lines that an edit adds and removes, or null when unknown. */
function editSize(part: TranscriptPart): [number, number] | null {
  if (part.kind !== "tool_call") return null;
  const a = args(part);
  if (!a) return null;
  if (part.tool === "write_file") return [lines(a.content), 0];
  if (part.tool !== "edit_file") return null;
  const pairs: unknown[] = Array.isArray(a.replacements) ? a.replacements : [a];
  let added = 0;
  let removed = 0;
  for (const pair of pairs) {
    if (typeof pair !== "object" || pair === null) continue;
    const p = pair as Record<string, unknown>;
    added += lines(p.new_text);
    removed += lines(p.old_text);
  }
  return [added, removed];
}

/** The files of an edit group with their added and removed lines. */
function editDetails(parts: TranscriptPart[]): StepDetail[] {
  const files = new Map<string, [number, number] | null>();
  for (const part of parts) {
    const path = pathOf(part);
    if (!path) continue;
    const size = editSize(part);
    const was = files.get(path);
    if (!files.has(path)) files.set(path, size);
    else if (was && size) files.set(path, [was[0] + size[0], was[1] + size[1]]);
    else files.set(path, null);
  }
  return [...files].map(([path, size]) => {
    if (!size) return { text: path, tone: "plain" };
    const [added, removed] = size;
    const counts = [
      added ? `+${String(added)}` : "",
      removed ? `−${String(removed)}` : "",
    ]
      .filter(Boolean)
      .join(" ");
    return { text: counts ? `${path}  ${counts}` : path, tone: "add" };
  });
}

/** The failing test and its assertion, from the output of a test run. */
function testFailure(result: string | null): StepDetail[] {
  if (!result) return [];
  const all = result.split("\n").map((l) => l.trimEnd());
  const failed =
    all.find((l) => /^FAILED /.test(l)) ??
    all.find((l) => /::\S+ FAILED/.test(l)) ??
    all.find((l) => /\bFAIL\b/.test(l));
  const assertion = all.find((l) => /^E\s+\S/.test(l));
  const out: StepDetail[] = [];
  if (failed) out.push({ text: failed.replace(/^FAILED /, ""), tone: "error" });
  if (assertion)
    out.push({ text: assertion.replace(/^E\s+/, ""), tone: "error" });
  return out;
}

const MAX_DETAILS = 4;

function details(
  kind: StepKind,
  parts: TranscriptPart[],
  running: boolean,
): StepDetail[] {
  const out: StepDetail[] = [];
  if (kind === "edit") out.push(...editDetails(parts));
  if (kind === "test" || kind === "shell") {
    for (const part of parts) {
      if (part.kind !== "tool_call" || !stepFailed(part)) continue;
      const lines = kind === "test" ? testFailure(part.result) : [];
      if (lines.length > 0) out.push(...lines);
      else {
        const command = commandOf(part);
        const result = resultText(part);
        const code = exitCode(result);
        const why =
          code == null ? failureNotice(result) : `exit ${String(code)}`;
        if (command)
          out.push({
            text: why == null ? command : `${command}  (${why})`,
            tone: "error",
          });
      }
    }
  }
  if (running) {
    const last = parts.at(-1);
    const command = last ? commandOf(last) : null;
    if (command) out.push({ text: command, tone: "plain" });
  }
  return out.slice(0, MAX_DETAILS);
}

function seconds(parts: TranscriptPart[], now: number): number | null {
  const starts = parts
    .map((p) => (p.at ? Date.parse(p.at) : NaN))
    .filter((t) => !Number.isNaN(t));
  if (starts.length === 0) return null;
  const ends = parts.map((p) => {
    if (p.kind === "tool_call" && p.status === "running") return now;
    const end = p.ended_at ?? p.at;
    return end ? Date.parse(end) : NaN;
  });
  const end = Math.max(...ends.filter((t) => !Number.isNaN(t)));
  const start = Math.min(...starts);
  return Number.isFinite(end) ? Math.max(0, (end - start) / 1000) : null;
}

function group(
  kind: StepKind,
  parts: TranscriptPart[],
  calls: TranscriptPart[],
  now: number,
): StepGroup {
  const running = parts.some(
    (p) => p.kind === "tool_call" && p.status === "running",
  );
  const [past, present] = KIND_NAMES[kind];
  return {
    key: parts[0]?.index ?? 0,
    kind,
    label: running ? present : past,
    parts,
    calls,
    count: parts.filter((p) => p.kind !== "background_result").length,
    failed: parts.filter(stepFailed).length,
    running,
    seconds: seconds(parts, now),
    details: details(kind, parts, running),
  };
}

/** The note names that the steps never show: the boilerplate of the
 * reviewer around its feedback. */
const HIDDEN_NOTES = new Set(["trajectory_judge.steering"]);

/** The note kind of each known note name. */
const NOTE_KIND: Record<string, NoteKind> = {
  "trajectory_judge.feedback": "judge",
  "system_reminders.reminder": "reminder",
  "report_stale_files.stale_files": "stale",
};

/** The file paths of a stale-file note: the list lines "- `path`". */
export function stalePaths(text: string): string[] {
  const out: string[] = [];
  for (const line of text.split("\n")) {
    const found = /^\s*-\s+`([^`]+)`\s*$/.exec(line);
    if (found?.[1]) out.push(found[1]);
  }
  return out;
}

/** The note of a part, or null when the part is no note or is hidden. */
function noteOf(part: TranscriptPart): StepNote | null {
  const at = "at" in part ? (part.at ?? null) : null;
  if (part.kind === "text") {
    if (part.final || !part.text.trim()) return null;
    const base = { key: part.index, name: null, count: 1, at, paths: [] };
    return { ...base, kind: "progress", text: part.text, part };
  }
  if (part.kind !== "note" || HIDDEN_NOTES.has(part.name)) return null;
  // An empty memory snapshot says nothing.
  if (
    part.name === "memory.snapshot" &&
    part.text.trim() === "[memory is empty]"
  )
    return null;
  const kind = NOTE_KIND[part.name] ?? "app";
  return {
    key: part.index,
    kind,
    name: part.name,
    text: part.text,
    count: 1,
    at,
    paths: kind === "stale" ? stalePaths(part.text) : [],
    part,
  };
}

/**
 * The groups of the steps of a turn and the notes between them (TASK-162).
 * `now` is the end of a running step. A note ends the group before it. A
 * reminder shows once, at its last place, with the count of its repeats:
 * its earlier places do not end a group.
 */
export function stepGroups(
  parts: TranscriptPart[],
  now: number = Date.now(),
): StepsSummary {
  const notes = new Map<number, StepNote>();
  const reminders = new Map<string, StepNote>();
  for (const part of parts) {
    const note = noteOf(part);
    if (!note) continue;
    if (note.kind === "reminder") {
      const was = reminders.get(note.text);
      if (was) notes.delete(was.key);
      note.count = (was?.count ?? 0) + 1;
      reminders.set(note.text, note);
    }
    notes.set(note.key, note);
  }
  const groups: StepGroup[] = [];
  const items: StepItem[] = [];
  let kind: StepKind | null = null;
  let run: TranscriptPart[] = [];
  let calls: TranscriptPart[] = [];
  let thinking: TranscriptPart[] = [];
  const close = () => {
    if (kind && run.length > 0) {
      const g = group(kind, run, calls, now);
      groups.push(g);
      items.push({ type: "group", group: g });
    }
    run = [];
    calls = [];
  };
  for (const part of parts) {
    if (part.kind === "thinking") {
      thinking.push(part);
      continue;
    }
    const note = notes.get(part.index);
    if (note && note.part === part) {
      close();
      kind = null;
      items.push({ type: "note", note });
      continue;
    }
    const k = stepKind(part);
    if (!k) continue;
    if (k !== kind) {
      close();
      kind = k;
    }
    calls.push(...thinking, part);
    thinking = [];
    run.push(part);
  }
  close();
  // Thinking after the last step goes to the last group.
  const last = groups.at(-1);
  if (last && thinking.length > 0) last.calls.push(...thinking);
  return {
    groups,
    items,
    steps: groups.reduce(
      (n, g) => n + g.parts.filter((p) => p.kind === "tool_call").length,
      0,
    ),
    failed: groups.reduce((n, g) => n + g.failed, 0),
    current: groups.find((g) => g.running) ?? null,
  };
}

/** A duration as "0:21", "4:05" or "1:02:10". */
export function clock(total: number): string {
  const s = Math.round(total);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, "0");
  return h > 0
    ? `${String(h)}:${String(m).padStart(2, "0")}:${sec}`
    : `${String(m)}:${sec}`;
}

/** A turn length as "45 s", "8 min" or "1 h 12 min". */
export function span(total: number): string {
  const s = Math.round(total);
  if (s < 60) return `${String(s)} s`;
  const m = Math.round(s / 60);
  if (m < 60) return `${String(m)} min`;
  const h = Math.floor(m / 60);
  return m % 60 ? `${String(h)} h ${String(m % 60)} min` : `${String(h)} h`;
}
