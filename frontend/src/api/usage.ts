import { queryOptions } from "@tanstack/react-query";
import { request } from "./client";

// The use of an agent today (TASK-162, docs/api.md "Use of an agent
// today"): the daily budgets of the agent and of its harness (TASK-208.4),
// and the calls and tokens of the agent. The status next to Send shows it.

export interface BudgetUse {
  spent_usd: number;
  reserved_usd: number;
  budget_usd: number;
}

export interface UsageToday {
  agent_id: string;
  /** The budget day: the local day of HA. */
  day: string;
  resets_at: string;
  agent: BudgetUse;
  /** The budget of all agents of the harness of the agent. */
  harness: BudgetUse & { kind: string };
  usage: {
    model_calls: number;
    input_tokens: number;
    cache_read_tokens: number;
    output_tokens: number;
    reasoning_tokens: number;
  };
}

/** Below "inspect": a turn start or end (`code_wakes`) refreshes it. */
export const usageKey = (agentId: string) =>
  ["inspect", "usage-today", agentId] as const;

/** A slow refresh, for the spend of other agents and of sub-agents. */
export const USAGE_POLL_MS = 60_000;

export const usageTodayQuery = (agentId: string) =>
  queryOptions({
    queryKey: usageKey(agentId),
    queryFn: () =>
      request<UsageToday>("GET", `api/agents/${agentId}/usage/today`),
    refetchInterval: USAGE_POLL_MS,
  });

// The budget of each agent today (TASK-182, docs/api.md "Budgets of all
// agents today"): the agent list shows a bar for each agent.

/** The OpenRouter credit balance (TASK-186); null without a key. */
export interface CreditStatus {
  balance_usd: number | null;
  total_usd: number | null;
  used_usd: number | null;
  checked_at: string | null;
  threshold_usd: number;
  low: boolean;
  error: string | null;
}

export interface BudgetsToday {
  day: string;
  resets_at: string;
  /** The budget of each harness, by kind (TASK-208.4). */
  harnesses: Record<string, BudgetUse>;
  /** The budget of the calls of no agent. */
  no_agent: BudgetUse;
  agents: (BudgetUse & { agent_id: string; kind: string })[];
  credit: CreditStatus | null;
}

/** Below "inspect", as `usageKey`, but not a prefix of it. */
export const budgetsKey = ["inspect", "budgets-today"] as const;

export const budgetsTodayQuery = () =>
  queryOptions({
    queryKey: budgetsKey,
    queryFn: () => request<BudgetsToday>("GET", "api/usage/today"),
    refetchInterval: USAGE_POLL_MS,
  });
