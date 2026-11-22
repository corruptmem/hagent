import type { AgentSummary } from "../api/types";
import { ADMIN } from "../help";

/** The key of the built-in admin agent (`builtin_key`). */
export const ADMIN_KEY = "admin";

/** The live admin agent in a list of agents, or undefined. */
export function findAdmin(
  agents: AgentSummary[] | undefined,
): AgentSummary | undefined {
  return agents?.find((a) => a.builtin_key === ADMIN_KEY);
}

/**
 * The item that a chat with the admin agent is about (task-31.3). The chat
 * route takes it as the `about` search parameter:
 * `agent:<id>`, `rule:<agent id>:<rule id>` or `invocation:<id>`.
 */
export type About =
  | { kind: "agent"; agentId: string }
  | { kind: "rule"; agentId: string; ruleId: string }
  | { kind: "invocation"; invocationId: string };

const ID = "[a-zA-Z0-9_-]{1,64}";
const ABOUT = new RegExp(`^(agent:${ID}|rule:${ID}:${ID}|invocation:${ID})$`);

/** The search value of an item. */
export function aboutValue(about: About): string {
  switch (about.kind) {
    case "agent":
      return `agent:${about.agentId}`;
    case "rule":
      return `rule:${about.agentId}:${about.ruleId}`;
    case "invocation":
      return `invocation:${about.invocationId}`;
  }
}

/** A valid `about` search value, or undefined. */
export function parseAbout(value: unknown): string | undefined {
  return typeof value === "string" && ABOUT.test(value) ? value : undefined;
}

/** The start of the first message for an `about` search value. */
export function aboutText(value: string, agentName?: string): string {
  const [kind, a = "", b = ""] = value.split(":");
  if (kind === "agent") return ADMIN.context.agent(a, agentName);
  if (kind === "rule") return ADMIN.context.rule(a, b);
  return ADMIN.context.invocation(a);
}
