import type { HarnessDescriptor } from "../../api/types";
import { hasCommand } from "../../harnesses/descriptors";

// The slash commands of the chat composer (TASK-161). They replace the
// removed tabs. A command opens a view in the chat or runs an action. A
// view is local to the operator: the chat does not send it to the agent.

/** A view that a slash command opens. */
export type ChatView =
  | "goal"
  | "plan"
  | "outputs"
  | "triggers"
  | "definition"
  | "permissions"
  | "knowledge"
  | "skills";

/** An action that a slash command runs. */
export type ChatAction =
  "shadow" | "live" | "disable" | "enable" | "compact" | "review";

export interface SlashCommand {
  /** The name after the slash. */
  name: string;
  /** One short phrase. */
  help: string;
  group: "Look" | "Configure" | "Mode" | "Context";
  view?: ChatView;
  action?: ChatAction;
  /** Only for a harness that names the command in its descriptor
   * (`commands`, TASK-208.3). */
  harness?: true;
  /** Other names of the command, for example the name of an old tab. */
  aliases?: string[];
}

export const COMMANDS: SlashCommand[] = [
  {
    name: "goal",
    help: "Goal, done criteria and status",
    group: "Look",
    view: "goal",
    harness: true,
  },
  {
    name: "plan",
    help: "Plan steps and their waits",
    group: "Look",
    view: "plan",
    harness: true,
  },
  {
    name: "outputs",
    help: "What the agent writes to Home Assistant",
    group: "Look",
    view: "outputs",
  },
  {
    name: "triggers",
    help: "Time and event triggers",
    group: "Look",
    view: "triggers",
    aliases: ["schedules"],
  },
  {
    name: "definition",
    help: "Model, budget, limits and operator instructions",
    group: "Configure",
    view: "definition",
  },
  {
    name: "permissions",
    help: "Home Assistant scope and tools",
    group: "Configure",
    view: "permissions",
  },
  {
    name: "knowledge",
    help: "Knowledge stores",
    group: "Configure",
    view: "knowledge",
  },
  { name: "skills", help: "Skills", group: "Configure", view: "skills" },
  {
    name: "shadow",
    help: "Record external writes, do not make them",
    group: "Mode",
    action: "shadow",
    harness: true,
  },
  {
    name: "live",
    help: "Make external writes",
    group: "Mode",
    action: "live",
    harness: true,
  },
  {
    name: "disable",
    help: "Turn the agent off",
    group: "Mode",
    action: "disable",
  },
  {
    name: "enable",
    help: "Turn the agent on",
    group: "Mode",
    action: "enable",
  },
  {
    name: "compact",
    help: "Compact the history now",
    group: "Context",
    action: "compact",
  },
  {
    name: "review",
    help: "Run a review now",
    group: "Context",
    action: "review",
    harness: true,
  },
];

/**
 * The window width from which a view opens as a side panel next to the
 * chat (TASK-183). The chat needs about 560 px for its composer toolbar,
 * the panel at least 420 px, and the panel border and the chat padding
 * take the rest. Below this width a view opens as a full-screen modal.
 * styles.css uses the same width (`.chat-side`).
 */
export const SIDE_PANEL_QUERY = "(min-width: 1000px)";

export const VIEW_TITLE: Record<ChatView, string> = {
  goal: "Goal",
  plan: "Plan",
  outputs: "Outputs",
  triggers: "Triggers",
  definition: "Definition",
  permissions: "Permissions",
  knowledge: "Knowledge",
  skills: "Skills",
};

const VIEWS = new Set<string>(Object.keys(VIEW_TITLE));

/**
 * The search of the chat route: the open view, and the selected output of
 * the outputs view.
 */
export function chatSearch(search: Record<string, unknown>): {
  view?: ChatView;
  output?: string;
} {
  const out: { view?: ChatView; output?: string } = {};
  const view = search.view;
  if (typeof view === "string" && VIEWS.has(view)) out.view = view as ChatView;
  if (out.view === "outputs" && typeof search.output === "string")
    out.output = search.output;
  return out;
}

/** The commands of an agent of the harness `harness` that match the typed
 * `query`. With no harness, only the commands of every harness. */
export function matchCommands(
  query: string,
  harness?: HarnessDescriptor,
): SlashCommand[] {
  const q = query.replace(/^\//, "").trim().toLowerCase();
  return COMMANDS.filter(
    (c) => !c.harness || hasCommand(harness, c.name),
  ).filter(
    (c) =>
      !q ||
      c.name.startsWith(q) ||
      (c.aliases ?? []).some((a) => a.startsWith(q)) ||
      c.help.toLowerCase().includes(q),
  );
}

/** The command that the text names exactly ("/goal"), or null. */
export function exactCommand(
  text: string,
  harness?: HarnessDescriptor,
): SlashCommand | null {
  const name = slashWord(text);
  if (!name) return null;
  return (
    matchCommands("", harness).find(
      (c) => c.name === name || (c.aliases ?? []).includes(name),
    ) ?? null
  );
}

/**
 * The command word of a text that is only "/word", or null. Such a text
 * never goes to the agent: it runs a command or shows "No command".
 */
export function slashWord(text: string): string | null {
  return /^\/([a-z][a-z-]*)\s*$/.exec(text.trim())?.[1] ?? null;
}
