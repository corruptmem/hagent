// The mode word and the initials of an agent in the top bar (TASK-161).

export type AgentModeWord = "off" | "shadow" | "live";

/** The mode of an agent for the drop-down: off, shadow or live. */
export function agentMode(agent: {
  enabled: boolean;
  mode?: string | undefined;
}): AgentModeWord {
  if (!agent.enabled) return "off";
  return agent.mode === "shadow" ? "shadow" : "live";
}

export const MODE_WORD: Record<AgentModeWord, string> = {
  off: "Off",
  shadow: "Shadow",
  live: "Live",
};

/** Up to two letters of the agent name. */
export function initials(name: string): string {
  const words = name.split(/[\s_-]+/).filter((w) => /[\p{L}\p{N}]/u.test(w));
  const letters = words
    .slice(0, 2)
    .map((w) => w.replace(/[^\p{L}\p{N}]/gu, "").charAt(0))
    .join("");
  return (letters || name.slice(0, 2)).toUpperCase();
}
