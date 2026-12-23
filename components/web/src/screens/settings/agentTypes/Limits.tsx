/** The pages that hold only number fields: Budget and Retention. Each field saves itself. */
import type {
  RecordRetention,
  ScopedSettings,
  TraceLimits,
} from "../../../api/types";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { has } from "../model";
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

/** The audit rows and the chat rows. */
const RECORD_PARTS = [
  ["audit_read_days", 1, 3660],
  ["audit_reads_per_agent", 1000, 100000000],
  ["chat_days", 2, 3660],
  ["chats_per_agent", 100, 10000000],
] as const satisfies readonly [keyof RecordRetention, number, number][];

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
  const section = has(data, "record_retention")
    ? SECTION.retention
    : SECTION.traceLimits;
  return (
    <SettingCard title={section.title} help={section.intro}>
      <NumberParts data={data} name="record_retention" parts={RECORD_PARTS} />
      <NumberParts data={data} name="trace_limits" parts={TRACE_PARTS} />
    </SettingCard>
  );
}
