/**
 * The pages of the settings (TASK-231.4). The sidebar shows them in this
 * order, and each has the stable URL `/settings/<scope>/<id>`. The page
 * lists name no agent type: an agent type shows a page when it has a
 * setting of it.
 */
import type { ComponentType } from "react";
import type {
  HarnessDescriptor,
  ScopedSettings,
  SettingName,
} from "../../api/types";
import { KNOWLEDGE_STORES, hasFeature } from "../../harnesses/descriptors";
import { KnowledgePage } from "./agentTypes/Knowledge";
import {
  BudgetPage,
  RetentionPage,
  SandboxPage,
  WorkspacesPage,
} from "./agentTypes/Limits";
import { ModelsPage } from "./agentTypes/Models";
import { NetworkPage } from "./agentTypes/Network";
import { PromptsPage } from "./agentTypes/Prompts";
import { SkillsPage } from "./agentTypes/Skills";
import { Appearance } from "./general/Appearance";
import { GitHub } from "./general/GitHub";
import { Notifications } from "./general/Notifications";
import { Pricing } from "./general/Pricing";
import { Providers } from "./general/Providers";
import { System } from "./general/System";
import { hasAny } from "./model";
import { GENERAL } from "./scopes";

export interface SettingsPage {
  /** The last part of the URL. */
  id: string;
  title: string;
  Content: ComponentType<{ data: ScopedSettings }>;
}

/** The first page. It needs no API data: the browser keeps the theme. */
export const FIRST_PAGE = "appearance";

export const GENERAL_PAGES: readonly SettingsPage[] = [
  { id: FIRST_PAGE, title: "Appearance", Content: Appearance },
  { id: "providers", title: "Providers", Content: Providers },
  { id: "github", title: "GitHub", Content: GitHub },
  { id: "pricing", title: "Pricing", Content: Pricing },
  { id: "notifications", title: "Notifications", Content: Notifications },
  { id: "system", title: "System", Content: System },
];

interface AgentTypePage extends SettingsPage {
  /** The page shows when the agent type has one of these settings. */
  settings?: readonly SettingName[];
  /** The page shows when the agent type has this feature. */
  feature?: string;
}

const AGENT_TYPE_PAGES: readonly AgentTypePage[] = [
  {
    id: "budget",
    title: "Budget",
    Content: BudgetPage,
    settings: ["daily_budget_usd", "agent_daily_budget_usd"],
  },
  {
    id: "models",
    title: "Models",
    Content: ModelsPage,
    settings: [
      "allowed_models",
      "job_models",
      "decision_models",
      "refusal_fallback_model",
    ],
  },
  {
    id: "skills",
    title: "Skills",
    Content: SkillsPage,
    settings: ["library_skills_default"],
  },
  // The embedding model of the agent type is not a setting of
  // `api/settings`.
  {
    id: "knowledge",
    title: "Knowledge",
    Content: KnowledgePage,
    feature: KNOWLEDGE_STORES,
  },
  {
    id: "prompts",
    title: "Prompts",
    Content: PromptsPage,
    settings: [
      "review_prompt",
      "summary_instructions",
      "default_cache_lifetime",
    ],
  },
  {
    id: "workspaces",
    title: "Workspaces",
    Content: WorkspacesPage,
    settings: [
      "workspace_quota_mb",
      "workspace_max_entries",
      "tool_result_threshold_chars",
      "tool_result_retention_days",
      "repo_git_warning_mb",
      "commit_reminder_hours",
    ],
  },
  {
    id: "sandbox",
    title: "Sandbox",
    Content: SandboxPage,
    settings: [
      "sandbox_limits",
      "sandbox_min_free_disk_mb",
      "rule_backtest_cases",
      "rule_backtest_seconds",
    ],
  },
  {
    id: "retention",
    title: "Retention",
    Content: RetentionPage,
    settings: ["code_retention", "pipeline_retention", "trace_limits"],
  },
  // TASK-210.40: the refused networks of the egress proxy.
  {
    id: "network",
    title: "Network",
    Content: NetworkPage,
    settings: ["egress_refused_networks"],
  },
];

/** True when only the descriptor of an agent type tells if it has the page
 * `id`. */
export function needsDescriptor(id: string | undefined): boolean {
  return AGENT_TYPE_PAGES.some((p) => p.id === id && p.feature !== undefined);
}

/** The pages of one scope, in the order of the sidebar. */
export function pagesOf(
  view: ScopedSettings,
  harness: HarnessDescriptor | undefined,
): readonly SettingsPage[] {
  if (view.scope.scope === GENERAL) return GENERAL_PAGES;
  return AGENT_TYPE_PAGES.filter(
    (page) =>
      (page.settings !== undefined && hasAny(view, page.settings)) ||
      (page.feature !== undefined && hasFeature(harness, page.feature)),
  );
}
