import type { ReactNode } from "react";
import type { ScopedSettings } from "../../../api/types";
import { SettingsDefaults } from "../SettingsForm";
import { AgentModels } from "./AgentModels";
import { Budgets } from "./Budgets";
import { CacheLifetimeSetting } from "./CacheLifetime";
import { DecisionModels } from "./DecisionModels";
import { Embedding } from "./Embedding";
import { JobModels } from "./JobModels";
import { PromptSettings } from "./Prompts";
import { RetentionSettings } from "./Retention";
import { SandboxSettings } from "./Sandbox";
import { WorkspaceQuota } from "./Workspaces";

// The pages of one agent type (TASK-231.4). They hold the sections from
// before the redesign, one file each. TASK-231.5 rebuilds them.

/** The defaults context of a page. A key on each section starts its form
 * again when its stored values change. */
function Page({
  data,
  children,
}: {
  data: ScopedSettings;
  children: ReactNode;
}) {
  return <SettingsDefaults data={data}>{children}</SettingsDefaults>;
}

/** A key from the stored values of `names`. */
function storedKey(
  data: ScopedSettings,
  ...names: (keyof ScopedSettings["settings"])[]
): string {
  return JSON.stringify(names.map((n) => data.settings[n] ?? null));
}

export function BudgetPage({ data }: { data: ScopedSettings }) {
  return (
    <Page data={data}>
      <Budgets
        key={storedKey(data, "daily_budget_usd", "agent_daily_budget_usd")}
        data={data}
      />
    </Page>
  );
}

export function ModelsPage({ data }: { data: ScopedSettings }) {
  return (
    <Page data={data}>
      <AgentModels
        key={storedKey(
          data,
          "repo_git_warning_mb",
          "commit_reminder_hours",
          "refusal_fallback_model",
          "allowed_models",
          "library_skills_default",
        )}
        data={data}
      />
      <JobModels key={storedKey(data, "job_models")} data={data} />
      <DecisionModels key={storedKey(data, "decision_models")} data={data} />
    </Page>
  );
}

export function KnowledgePage({ data }: { data: ScopedSettings }) {
  return (
    <Page data={data}>
      <Embedding />
    </Page>
  );
}

export function PromptsPage({ data }: { data: ScopedSettings }) {
  return (
    <Page data={data}>
      <PromptSettings
        key={storedKey(data, "review_prompt", "summary_instructions")}
        data={data}
      />
      <CacheLifetimeSetting data={data} />
    </Page>
  );
}

export function WorkspacesPage({ data }: { data: ScopedSettings }) {
  return (
    <Page data={data}>
      <WorkspaceQuota
        key={storedKey(
          data,
          "workspace_quota_mb",
          "workspace_max_entries",
          "tool_result_threshold_chars",
          "tool_result_retention_days",
        )}
        data={data}
      />
    </Page>
  );
}

export function SandboxPage({ data }: { data: ScopedSettings }) {
  return (
    <Page data={data}>
      <SandboxSettings
        key={storedKey(
          data,
          "sandbox_limits",
          "sandbox_min_free_disk_mb",
          "rule_backtest_cases",
          "rule_backtest_seconds",
        )}
        data={data}
      />
    </Page>
  );
}

export function RetentionPage({ data }: { data: ScopedSettings }) {
  return (
    <Page data={data}>
      <RetentionSettings
        key={storedKey(data, "code_retention", "pipeline_retention")}
        data={data}
      />
    </Page>
  );
}
