import { createContext } from "react";

// The command links of an agent text (TASK-210.22). The text of an agent
// is model text, so a command link only opens a view: the owner of the
// context gives the known names, and no name of an action.

export interface MarkdownCommandSet {
  /** The title of the view of each known command word. */
  titles: ReadonlyMap<string, string>;
  onOpen: (name: string) => void;
}

/** Without a value, each `/word` is text. */
export const MarkdownCommands = createContext<MarkdownCommandSet | null>(null);

/** A slash and a word that end there: not `/files/x`, not `/notes.md`. */
export const COMMAND_WORD = /\/([a-z][a-z-]{0,30})(?![\w/-])(?![.?=:#&@]\w)/y;
