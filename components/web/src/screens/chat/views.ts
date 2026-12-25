// The slash commands of the chat composer (TASK-161). A command opens a
// panel of the chat or runs an action. A panel is local to the operator:
// the chat does not send it to the agent. The harness of the agent gives
// the list of its commands (TASK-210.22).

/** An action that a slash command runs. */
export type ChatAction = "disable" | "enable";

export interface SlashCommand {
  /** The name after the slash. */
  name: string;
  /** One short phrase. */
  help: string;
  /** The heading above the command in the list. */
  group?: string;
  /** The panel of the chat (`?view=`). */
  view?: string;
  action?: ChatAction;
  /** Other names of the command, for example the name of an old tab. */
  aliases?: string[];
}

/** The commands that act on the agent. Each chat has them. */
export const ACTIONS: readonly SlashCommand[] = [
  { name: "disable", help: "Turn the agent off", action: "disable" },
  { name: "enable", help: "Turn the agent on", action: "enable" },
];

/**
 * The window width from which a panel opens next to the chat (TASK-183).
 * The chat needs about 560 px for its composer toolbar, the panel at least
 * 420 px, and the panel border and the chat padding take the rest. Below
 * this width a panel opens as a full-screen modal. styles.css uses the same
 * width.
 */
export const SIDE_PANEL_QUERY = "(min-width: 1000px)";

/**
 * The search of the chat route: the open panel, the selected output of the
 * outputs panel, and the message that a notice opens (TASK-267.4). The route does not know the harness of the agent, so
 * it keeps each name (TASK-210.22). The chat ignores a name that it does
 * not know.
 */
export function chatSearch(search: Record<string, unknown>): {
  view?: string;
  output?: string;
  message?: string;
} {
  const out: { view?: string; output?: string; message?: string } = {};
  const message = search.message;
  if (typeof message === "string" && /^post-[0-9a-f]{32}$/.test(message))
    out.message = message;
  const view = search.view;
  if (typeof view === "string" && /^[a-z][a-z-]{0,30}$/.test(view))
    out.view = view;
  if (out.view === "outputs" && typeof search.output === "string")
    out.output = search.output;
  return out;
}

/** The commands that match the typed `query`. */
export function matchCommands(
  query: string,
  commands: readonly SlashCommand[],
): SlashCommand[] {
  const q = query.replace(/^\//, "").trim().toLowerCase();
  return commands.filter(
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
  commands: readonly SlashCommand[],
): SlashCommand | null {
  const name = slashWord(text);
  if (!name) return null;
  return (
    commands.find((c) => c.name === name || (c.aliases ?? []).includes(name)) ??
    null
  );
}

/**
 * The command word of a text that is only "/word", or null. Such a text
 * never goes to the agent: it runs a command or shows "No command".
 */
export function slashWord(text: string): string | null {
  return /^\/([a-z][a-z-]*)\s*$/.exec(text.trim())?.[1] ?? null;
}
