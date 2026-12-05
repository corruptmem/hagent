import type { TranscriptSource, TranscriptTurn } from "../../api/transcript";
import type { IconName } from "../../components/ui";
import { TURN_TEXT } from "../../help";
import { asTrigger, type TriggerBlock } from "./trigger";

// What started a turn (TASK-162, design boards "Heating Controller (code):
// live turns, dark" and "Turn prompts and notes, dark"). One pill on a
// divider line names each source of the turn. The pill opens one card with
// a section for each source other than a chat message: the message of the
// operator keeps its own bubble.

/** One part of the pill: an icon, a word and an ID in code type. */
export interface PillItem {
  icon: IconName | null;
  text: string;
  code?: string;
}

export type ResumeCause = "goal" | "budget" | "interrupted";

/** The pill and the card of the start of one turn. */
export interface TurnStart {
  items: PillItem[];
  /** The sources of the card, in the order of the boards. */
  sections: TranscriptSource[];
  /** True when the operator wrote to this turn. */
  chat: boolean;
  /** True for a pill with no card: a goal follow-up alone. */
  plain: boolean;
}

/** True for a schedule from before triggers (TASK-160): the `schedule`
 * kind, or a trigger block with the ID `schedule` and no type. */
export function isOldSchedule(source: TranscriptSource): boolean {
  if (source.kind === "schedule") return true;
  if (source.kind !== "trigger") return false;
  const t = asTrigger(source.data);
  return t != null && t.id === "schedule" && t.type == null;
}

/** The trigger block of a source of a trigger fire, or null. */
export function triggerOf(source: TranscriptSource): TriggerBlock | null {
  return source.kind === "trigger" && !isOldSchedule(source)
    ? asTrigger(source.data)
    : null;
}

/** The cause of a resume source, or null. */
export function resumeCause(source: TranscriptSource): ResumeCause | null {
  if (source.kind !== "resume") return null;
  const data = source.data as { cause?: unknown } | null;
  const cause = data?.cause;
  return cause === "goal" || cause === "budget" || cause === "interrupted"
    ? cause
    : null;
}

/** The order of the sections in the card. */
const ORDER: Record<string, number> = {
  trigger: 0,
  commit_reminder: 1,
  resume: 2,
  schedule: 3,
  agent_toml: 4,
  error: 5,
  invalid_result: 6,
  attention: 7,
  warning: 8,
  dropped: 9,
};

function rank(source: TranscriptSource): number {
  if (isOldSchedule(source)) return ORDER.schedule ?? 3;
  return ORDER[source.kind] ?? 10;
}

function item(source: TranscriptSource): PillItem | null {
  switch (source.kind) {
    case "chat":
      return null;
    case "trigger":
    case "schedule": {
      const t = triggerOf(source);
      if (!t) return { icon: "clock", text: "Schedule" };
      return {
        icon: t.type === "event" ? "bolt" : "clock",
        text: "Trigger",
        code: t.id,
      };
    }
    case "commit_reminder":
      return { icon: "commit", text: "Commit reminder" };
    case "resume":
      return { icon: "resume", text: "Resume" };
    case "agent_toml":
      return {
        icon: "package",
        text: source.events.some((e) => e.kind === "agent_toml_apply_failed")
          ? "App update failed"
          : "App update",
      };
    case "error":
      return { icon: "error", text: "Code error" };
    case "invalid_result":
      return { icon: "error", text: "Invalid result" };
    case "attention":
      return { icon: "flag", text: "Attention" };
    case "warning":
      return { icon: "bell", text: "Warning" };
    case "dropped":
      return { icon: "drop", text: "Dropped" };
  }
}

/** The pill and the card of the start of a turn. */
export function turnStart(turn: Pick<TranscriptTurn, "sources">): TurnStart {
  const chat = turn.sources.some((s) => s.kind === "chat");
  const sections = turn.sources
    .filter((s) => s.kind !== "chat")
    .map((s, i) => [s, i] as const)
    .sort((a, b) => rank(a[0]) - rank(b[0]) || a[1] - b[1])
    .map(([s]) => s);
  // A resume alone: "Resumed · <cause>". A goal follow-up has nothing more
  // to show, so its pill is plain.
  const [only] = sections;
  if (!chat && sections.length === 1 && only?.kind === "resume") {
    const cause = resumeCause(only);
    return {
      items: [
        { icon: "resume", text: TURN_TEXT.resumed },
        ...(cause ? [{ icon: null, text: TURN_TEXT.resumeLabel[cause] }] : []),
      ],
      sections,
      chat,
      plain: cause === "goal",
    };
  }
  const items: PillItem[] = chat
    ? [{ icon: "reply", text: TURN_TEXT.responding }]
    : [];
  // An old schedule shows in the pill only when nothing else does.
  const named = sections.filter((s) => !isOldSchedule(s));
  for (const s of named.length > 0 ? named : sections) {
    const found = item(s);
    if (found) items.push(found);
  }
  return { items, sections, chat, plain: sections.length === 0 };
}

/** The state of a file of a commit reminder: git status in short form. */
export type FileState = "changed" | "new" | "deleted" | "other";

/** The files of a commit reminder: `git status --porcelain` lines. */
export function commitFiles(
  files: unknown,
): { state: FileState; path: string }[] {
  if (!Array.isArray(files)) return [];
  return files
    .filter((f): f is string => typeof f === "string" && f.length > 3)
    .map((line) => {
      const code = line.slice(0, 2);
      const path = line.slice(3);
      const state: FileState =
        code === "??" || code.includes("A")
          ? "new"
          : code.includes("D")
            ? "deleted"
            : code.includes("M") || code.includes("R")
              ? "changed"
              : "other";
      return { state, path };
    });
}
