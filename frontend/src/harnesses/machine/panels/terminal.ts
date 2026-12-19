/** The parts of the terminal panel (TASK-258) that are not React. */
import { wsUrl } from "../../../base";

/** The largest part of the input in one message. The app takes 64 KiB. */
export const INPUT_PART = 32 * 1024;

/** The texts of the error codes of the app. */
const ERRORS: Partial<Record<string, string>> = {
  machine_not_running: "The machine is off. Start it to open a terminal.",
  busy: "Too many terminals are open. Close one and try again.",
  agent_not_found: "This agent has no machine.",
  harness_unavailable: "The machine harness does not run.",
  timeout: "The machine did not answer in time.",
  open_failed: "The app could not open a terminal in the machine.",
  audit_failed: "The app could not record the terminal, so it did not open it.",
};

/** The keys that a phone keyboard does not have. */
export const KEYS: readonly { label: string; title: string; data: string }[] = [
  { label: "Esc", title: "Escape", data: "\x1b" },
  { label: "Tab", title: "Tab", data: "\t" },
  { label: "^C", title: "Control C", data: "\x03" },
  { label: "^D", title: "Control D", data: "\x04" },
  { label: "←", title: "Left", data: "\x1b[D" },
  { label: "↑", title: "Up", data: "\x1b[A" },
  { label: "↓", title: "Down", data: "\x1b[B" },
  { label: "→", title: "Right", data: "\x1b[C" },
];

/** The URL of the terminal of an agent, with the size of the window. */
export function terminalUrl(agentId: string, cols: number, rows: number) {
  const query = new URLSearchParams({ cols: String(cols), rows: String(rows) });
  return wsUrl(
    `api/agents/${encodeURIComponent(agentId)}/machine/terminal?${query.toString()}`,
  );
}

/** The text of an error message of the app. */
export function errorText(data: { code?: unknown; message?: unknown }): string {
  const known = typeof data.code === "string" ? ERRORS[data.code] : undefined;
  if (known !== undefined) return known;
  return typeof data.message === "string"
    ? data.message
    : "The terminal stopped.";
}
