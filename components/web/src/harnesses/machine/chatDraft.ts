import { useCallback, useState } from "react";

/**
 * The unsent text of the message box, for each agent apart (TASK-263). The
 * browser keeps it (`localStorage`), so a reload, the back button and a
 * change of the agent do not lose it.
 */
const PREFIX = "hagent.draft.";

/** The stored draft, or "". A blocked storage gives "". */
export function readDraft(agentId: string): string {
  try {
    return window.localStorage.getItem(PREFIX + agentId) ?? "";
  } catch {
    return "";
  }
}

/**
 * Store the draft. An empty text removes it, and so does the start of a
 * command ("/mod"): it would open the list of commands after a reload.
 */
export function writeDraft(agentId: string, text: string): void {
  try {
    if (text && !/^\/\S*$/.test(text))
      window.localStorage.setItem(PREFIX + agentId, text);
    else window.localStorage.removeItem(PREFIX + agentId);
  } catch {
    // A blocked or full storage: the text lasts for this page only.
  }
}

/**
 * The text of the message box. The router makes a new chat for each agent,
 * so the first render reads the draft of that agent.
 */
export function useDraft(agentId: string): [string, (text: string) => void] {
  const [text, setText] = useState(() => readDraft(agentId));
  const set = useCallback(
    (next: string) => {
      setText(next);
      writeDraft(agentId, next);
    },
    [agentId],
  );
  return [text, set];
}
