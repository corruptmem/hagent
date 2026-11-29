/**
 * The definition fields that a code agent does not use (TASK-66.13.2,
 * design-code-first section 18). The code runtime does not read them:
 * pipeline parts (rollback, pipeline change limit, epochs and tool results,
 * retrieval into the prompt, the minimum wake-up), sub-agents, the private
 * memory, the analysis workspace and the skill library. The editor hides
 * them for a code agent, but keeps their values: a save sends the whole
 * definition. Each entry is a dotted path or the prefix of one.
 * `sandbox.runs_per_turn` stays: each test run and each one-off run of a
 * code turn counts toward it.
 */
export const RETIRED_FOR_CODE: readonly string[] = [
  "guardrails.max_pipeline_changes_per_day",
  "guardrails.sub_agent_depth",
  "guardrails.rollback",
  "tools.memory",
  "tools.manage",
  "tools.skill",
  "tools.workspace",
  "tools.sandbox",
  "workspace.eviction",
  "tool_results",
  "history",
  "skills",
  "retrieval",
  "knowledge.inject_main",
  "budget.max_tokens",
  "wake_up",
  "summary",
];

/** True when a code agent does not use the field at `path`. */
export function retiredForCode(path: string): boolean {
  return RETIRED_FOR_CODE.some((p) => path === p || path.startsWith(`${p}.`));
}
