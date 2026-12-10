import { useState } from "react";
import { FormSection } from "../../../components/defaults";
import { Field } from "../../../components/fields";
import { fieldProps, helpId } from "../../../components/helpProps";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { type ScopedSettings } from "../../../api/types";
import { has, inScope, numberText, text } from "../model";
import { usePatch } from "../usePatch";
import { SettingsError } from "../SettingsForm";

export function WorkspaceQuota({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const [quota, setQuota] = useState(
    numberText(data.settings.workspace_quota_mb),
  );
  const [entries, setEntries] = useState(
    numberText(data.settings.workspace_max_entries),
  );
  const [threshold, setThreshold] = useState(
    numberText(data.settings.tool_result_threshold_chars),
  );
  const [retention, setRetention] = useState(
    numberText(data.settings.tool_result_retention_days),
  );
  const paths = inScope(data, [
    "workspace_quota_mb",
    "workspace_max_entries",
    "tool_result_threshold_chars",
    "tool_result_retention_days",
  ]);
  if (!paths.length) return null;
  return (
    <FormSection
      legend={SECTION.workspace.title}
      help={SECTION.workspace.intro}
      paths={paths}
    >
      {has(data, "workspace_quota_mb") ? (
        <Field
          path="workspace_quota_mb"
          {...fieldProps(text("workspace_quota_mb"))}
        >
          <input
            id="workspace_quota_mb"
            aria-describedby={helpId("workspace_quota_mb")}
            type="number"
            min={1}
            max={100000}
            step="1"
            placeholder={String(data.defaults.workspace_quota_mb)}
            value={quota}
            onChange={(e) => {
              setQuota(e.target.value);
            }}
          />
        </Field>
      ) : null}
      {has(data, "workspace_max_entries") ? (
        <Field
          path="workspace_max_entries"
          {...fieldProps(text("workspace_max_entries"))}
        >
          <input
            id="workspace_max_entries"
            aria-describedby={helpId("workspace_max_entries")}
            type="number"
            min={100}
            max={1000000}
            step="1"
            placeholder={String(data.defaults.workspace_max_entries)}
            value={entries}
            onChange={(e) => {
              setEntries(e.target.value);
            }}
          />
        </Field>
      ) : null}
      {has(data, "tool_result_threshold_chars") ? (
        <Field
          path="tool_result_threshold_chars"
          {...fieldProps(text("tool_result_threshold_chars"))}
        >
          <input
            id="tool_result_threshold_chars"
            aria-describedby={helpId("tool_result_threshold_chars")}
            type="number"
            min={500}
            max={1000000}
            step="100"
            placeholder={String(data.defaults.tool_result_threshold_chars)}
            value={threshold}
            onChange={(e) => {
              setThreshold(e.target.value);
            }}
          />
        </Field>
      ) : null}
      {has(data, "tool_result_retention_days") ? (
        <Field
          path="tool_result_retention_days"
          {...fieldProps(text("tool_result_retention_days"))}
        >
          <input
            id="tool_result_retention_days"
            aria-describedby={helpId("tool_result_retention_days")}
            type="number"
            min={1}
            max={365}
            step="1"
            placeholder={String(data.defaults.tool_result_retention_days)}
            value={retention}
            onChange={(e) => {
              setRetention(e.target.value);
            }}
          />
        </Field>
      ) : null}
      <SettingsError error={patch.error} />
      <button
        type="button"
        className="primary"
        disabled={patch.isPending}
        aria-busy={patch.isPending}
        onClick={() => {
          patch.mutate({
            workspace_quota_mb: quota.trim() ? Number(quota) : null,
            workspace_max_entries: entries.trim() ? Number(entries) : null,
            tool_result_threshold_chars: threshold.trim()
              ? Number(threshold)
              : null,
            tool_result_retention_days: retention.trim()
              ? Number(retention)
              : null,
          });
        }}
      >
        Save workspace settings
      </button>
    </FormSection>
  );
}
