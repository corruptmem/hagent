/**
 * The message whose answer the chat does not have, for each agent apart
 * (TASK-292.41). The browser keeps it with the draft (`localStorage`), so a
 * reload keeps the client ID, and a send again makes no second message.
 */
import type { MachineFile } from "../../api/machineChat";

const PREFIX = "hagent.send.";

export interface Pending {
  id: string;
  /** What the message holds. A send of the same keeps the ID. */
  of: string;
  text: string;
  files: MachineFile[];
  /** The text and the files are in the box again. */
  back: boolean;
}

// For a blocked storage: it lasts for this page only.
const fallback = new Map<string, Pending | null>();

export function readPending(agentId: string): Pending | null {
  try {
    const found: unknown = JSON.parse(
      window.localStorage.getItem(PREFIX + agentId) ?? "null",
    );
    return found !== null && typeof found === "object"
      ? (found as Pending)
      : null;
  } catch {
    return fallback.get(agentId) ?? null;
  }
}

export function writePending(agentId: string, pending: Pending | null): void {
  fallback.set(agentId, pending);
  try {
    if (pending)
      window.localStorage.setItem(PREFIX + agentId, JSON.stringify(pending));
    else window.localStorage.removeItem(PREFIX + agentId);
  } catch {
    // A blocked or full storage: see `fallback`.
  }
}

/** Change the fields of the pending message, when there is one. */
export function changePending(agentId: string, change: Partial<Pending>): void {
  const found = readPending(agentId);
  if (found) writePending(agentId, { ...found, ...change });
}
