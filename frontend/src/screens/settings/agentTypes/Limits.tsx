/** The pages that hold only number fields: Budget, Workspaces, Sandbox and
 * Retention. Each field saves itself. */
import type {
  CodeRetention,
  PipelineRetention,
  SandboxLimits,
  ScopedSettings,
  TraceLimits,
} from "../../../api/types";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { has, hasAny } from "../model";
import { NumberParts, PlainNumber, SettingCard } from "../parts";

export function BudgetPage({ data }: { data: ScopedSettings }) {
  return (
    <SettingCard title={SECTION.budgets.title} help={SECTION.budgets.intro}>
      <PlainNumber data={data} name="daily_budget_usd" min={0} step={0.01} />
      <PlainNumber
        data={data}
        name="agent_daily_budget_usd"
        min={0}
        step={0.01}
      />
    </SettingCard>
  );
}

/** The workspaces, and the repositories of code agents. */
export function WorkspacesPage({ data }: { data: ScopedSettings }) {
  return (
    <>
      <SettingCard
        title={SECTION.workspace.title}
        help={SECTION.workspace.intro}
      >
        <PlainNumber
          data={data}
          name="workspace_quota_mb"
          min={1}
          max={100000}
        />
        <PlainNumber
          data={data}
          name="workspace_max_entries"
          min={100}
          max={1000000}
        />
        <PlainNumber
          data={data}
          name="tool_result_threshold_chars"
          min={500}
          max={1000000}
        />
        <PlainNumber
          data={data}
          name="tool_result_retention_days"
          min={1}
          max={365}
        />
      </SettingCard>
      {hasAny(data, ["repo_git_warning_mb", "commit_reminder_hours"]) ? (
        <SettingCard
          title={SECTION.repository.title}
          help={SECTION.repository.intro}
        >
          <PlainNumber
            data={data}
            name="repo_git_warning_mb"
            min={1}
            max={1000000}
          />
          <PlainNumber
            data={data}
            name="commit_reminder_hours"
            min={1}
            max={168}
          />
        </SettingCard>
      ) : null}
    </>
  );
}

const SANDBOX_PARTS = [
  ["cpu_seconds", 1, 600],
  ["wall_seconds", 1, 600],
  ["memory_mb", 256, 8192],
  ["processes", 1, 1024],
  ["run_memory_mb", 256, 32768],
  ["output_kb", 1, 1024],
  ["runs_per_turn", 1, 10000],
] as const satisfies readonly [keyof SandboxLimits, number, number][];

/** The sandbox limits. The sandbox check is on the System health page. */
export function SandboxPage({ data }: { data: ScopedSettings }) {
  return (
    <SettingCard title={SECTION.sandbox.title} help={SECTION.sandbox.intro}>
      <NumberParts data={data} name="sandbox_limits" parts={SANDBOX_PARTS} />
      <PlainNumber
        data={data}
        name="sandbox_min_free_disk_mb"
        min={100}
        max={1000000}
      />
      <PlainNumber data={data} name="rule_backtest_cases" min={1} max={1000} />
      <PlainNumber
        data={data}
        name="rule_backtest_seconds"
        min={10}
        max={3600}
      />
    </SettingCard>
  );
}

/** TASK-66.16: the audit and trace rows of code agents. */
const CODE_PARTS = [
  ["audit_read_days", 1, 3660],
  ["audit_reads_per_agent", 1000, 100000000],
  ["turn_days", 2, 3660],
  ["turns_per_agent", 100, 10000000],
  ["trace_days", 1, 3660],
  ["shadow_write_days", 2, 3660],
] as const satisfies readonly [keyof CodeRetention, number, number][];

/** TASK-219: the turns of pipeline agents. */
const PIPELINE_PARTS = [
  ["turn_days", 1, 3660],
  ["turns_per_agent", 10, 10000000],
] as const satisfies readonly [keyof PipelineRetention, number, number][];

/** TASK-210.18: the stored traces of machine agents. */
const TRACE_PARTS = [
  ["retention_days", 1, 90],
  ["agent_mib", 16, 1000000],
  ["install_mib", 16, 1000000],
  ["spans_per_request", 100, 100000],
  ["spans_per_hour", 1000, 10000000],
  ["spans_per_day", 1000, 100000000],
  ["mib_per_hour", 16, 1000000],
] as const satisfies readonly [keyof TraceLimits, number, number][];

export function RetentionPage({ data }: { data: ScopedSettings }) {
  const section = has(data, "code_retention")
    ? SECTION.retention
    : has(data, "trace_limits")
      ? SECTION.traceLimits
      : SECTION.pipelineRetention;
  return (
    <SettingCard title={section.title} help={section.intro}>
      <NumberParts data={data} name="code_retention" parts={CODE_PARTS} />
      <NumberParts
        data={data}
        name="pipeline_retention"
        parts={PIPELINE_PARTS}
      />
      <NumberParts data={data} name="trace_limits" parts={TRACE_PARTS} />
    </SettingCard>
  );
}
