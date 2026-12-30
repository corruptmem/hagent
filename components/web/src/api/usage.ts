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

// The spend of an agent this week (TASK-210.23, docs/api.md "Spend of an
// agent this week"): the same calls and the same days as the budget.

export interface SpendSource {
  kind: "model" | "sub_agents" | "embeddings" | "home_assistant";
  /** The provider and the model of a `model` row, else null. */
  name: string | null;
  calls: number;
  cost_usd: number;
}

export interface UsageWeek {
  agent_id: string;
  /** Today, the last entry of `days`. */
  day: string;
  /** 7 budget days, the oldest first. A day with no call has the cost 0. */
  days: { day: string; calls: number; cost_usd: number }[];
  /** What made the spend of today. */
  sources: SpendSource[];
  /** The agent has a sub-agent, or a deleted one has spend in the numbers. */
  sub_agents: boolean;
}

export const usageWeekQuery = (agentId: string) =>
  queryOptions({
    queryKey: ["inspect", "usage-week", agentId] as const,
    queryFn: () =>
      request<UsageWeek>("GET", `api/agents/${agentId}/usage/week`),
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

/** One budget day of a provider (docs/api.md "Provider spend by day"). */
export interface ProviderSpendDay {
  day: string;
  /** The spend that the provider reports. Null: not compared, or no interval. */
  provider_usd: number | null;
  /** The recorded cost of the same interval. Without one, of the whole day. */
  recorded_usd: number;
  /** The interval of both numbers. */
  since: string | null;
  until: string | null;
  /** The provider spend is above the recorded spend by more than the setting. */
  differs: boolean;
}

export interface ProviderSpendReport {
  since: string;
  threshold_usd: number;
  providers: {
    provider: string;
    compared: boolean;
    days: ProviderSpendDay[];
  }[];
}

export const providerSpendQuery = (days: number) =>
  queryOptions({
    queryKey: ["inspect", "provider-spend", days] as const,
    queryFn: () =>
      request<ProviderSpendReport>(
        "GET",
        `api/usage/providers?days=${String(days)}`,
      ),
    refetchInterval: USAGE_POLL_MS,
  });

export interface BudgetsToday {
  day: string;
  resets_at: string;
  /** The budget of each harness, by kind (TASK-208.4). */
  harnesses: Record<string, BudgetUse>;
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
