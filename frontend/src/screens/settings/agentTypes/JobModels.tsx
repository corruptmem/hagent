import { useState } from "react";
import { ModelSuggestions } from "../../../components/ModelSuggestions";
import { FormSection } from "../../../components/defaults";
import { sameValue } from "../../../components/defaultsContext";
import { Field } from "../../../components/fields";
import { fieldProps, helpId } from "../../../components/helpProps";
import { DEFINITION_FIELDS, SETTINGS_SECTIONS as SECTION } from "../../../help";
import { EFFORTS } from "../../chat/modelChoice";
import { TableWrap } from "../../../components/ui";
import {
  PROVIDERS,
  type DefaultJob,
  type ModelRef,
  type Provider,
  type ReasoningEffort,
  type ScopedSettings,
} from "../../../api/types";
import { PROVIDER_NAMES, has, text } from "../model";
import { usePatch } from "../usePatch";
import { SettingsError } from "../SettingsForm";

/** The jobs of a code agent (TASK-143), in the order of the API, and the
 * sub-agent default (TASK-168). */
const JOBS: readonly DefaultJob[] = [
  "chat_compaction",
  "advisor",
  "trajectory_judge",
  "smart_search",
  "file_understanding",
  "goal_verify",
  "sub_agent",
];
const SUB_AGENT_LABEL = "Sub-agent model";

/** The choice of one job: the chat model, or a model of a provider. */
interface JobRow {
  provider: Provider | "chat";
  model: string;
  effort: ReasoningEffort | "";
}
function jobRow(value: ModelRef | "chat" | undefined): JobRow {
  if (!value || value === "chat")
    return { provider: "chat", model: "", effort: "" };
  return {
    provider: value.provider,
    model: value.model,
    effort: value.reasoning_effort ?? "",
  };
}

function jobValue(row: JobRow): ModelRef | "chat" {
  if (row.provider === "chat") return "chat";
  return {
    provider: row.provider,
    model: row.model.trim(),
    reasoning_effort: row.effort || null,
  };
}

/**
 * The default model of each job of a code agent (TASK-168). The save
 * sends only the jobs that differ from the built-in default, or null when
 * no job differs.
 */
export function JobModels({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const defaults = data.defaults.job_models ?? {};
  const stored = data.settings.job_models ?? {};
  const [rows, setRows] = useState<Record<DefaultJob, JobRow>>(
    () =>
      Object.fromEntries(
        JOBS.map((job) => [job, jobRow(stored[job] ?? defaults[job])]),
      ) as Record<DefaultJob, JobRow>,
  );
  function setRow(job: DefaultJob, change: Partial<JobRow>) {
    setRows({ ...rows, [job]: { ...rows[job], ...change } });
  }
  function storedValue(): Partial<
    Record<DefaultJob, ModelRef | "chat">
  > | null {
    const out: Partial<Record<DefaultJob, ModelRef | "chat">> = {};
    for (const job of JOBS) {
      const value = jobValue(rows[job]);
      if (!sameValue(value, jobValue(jobRow(defaults[job])))) out[job] = value;
    }
    return Object.keys(out).length ? out : null;
  }
  const incomplete = JOBS.some(
    (job) => rows[job].provider !== "chat" && !rows[job].model.trim(),
  );
  const describedBy = helpId("job_models");
  return !has(data, "job_models") ? null : (
    <FormSection
      legend={SECTION.jobModels.title}
      help={SECTION.jobModels.intro}
      paths={["job_models"]}
    >
      <Field path="job_models" {...fieldProps(text("job_models"))}>
        <TableWrap>
          <table data-path="job_models">
            <thead>
              <tr>
                <th scope="col">Job</th>
                <th scope="col">Provider</th>
                <th scope="col">Model</th>
                <th scope="col">Effort</th>
              </tr>
            </thead>
            <tbody>
              {JOBS.map((job) => {
                const row = rows[job];
                const label =
                  job === "sub_agent"
                    ? SUB_AGENT_LABEL
                    : (DEFINITION_FIELDS[`models.jobs.${job}`]?.label ?? job);
                const chat = row.provider === "chat";
                return (
                  <tr key={job} data-path={`job_models.${job}`}>
                    <th scope="row">{label}</th>
                    <td>
                      <select
                        aria-label={`${label} provider`}
                        aria-describedby={describedBy}
                        value={row.provider}
                        onChange={(e) => {
                          // A model ID of one provider is no model ID of
                          // another, so a provider change clears the model
                          // and the effort.
                          setRow(job, {
                            provider: e.target.value as JobRow["provider"],
                            model: "",
                            effort: "",
                          });
                        }}
                      >
                        <option value="chat">Chat model</option>
                        {PROVIDERS.map((p) => (
                          <option key={p} value={p}>
                            {PROVIDER_NAMES[p]}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td>
                      <input
                        aria-label={label}
                        aria-describedby={describedBy}
                        list={chat ? undefined : `job-models-${job}`}
                        disabled={chat}
                        value={row.model}
                        onChange={(e) => {
                          setRow(job, { model: e.target.value });
                        }}
                      />
                      {chat ? null : (
                        <ModelSuggestions
                          id={`job-models-${job}`}
                          provider={row.provider as Provider}
                        />
                      )}
                    </td>
                    <td>
                      <select
                        aria-label={`${label} effort`}
                        aria-describedby={describedBy}
                        disabled={chat}
                        value={row.effort}
                        onChange={(e) => {
                          setRow(job, {
                            effort: e.target.value as JobRow["effort"],
                          });
                        }}
                      >
                        <option value="">Provider default</option>
                        {EFFORTS.map((effort) => (
                          <option key={effort} value={effort}>
                            {effort}
                          </option>
                        ))}
                      </select>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </TableWrap>
      </Field>
      <button
        type="button"
        disabled={patch.isPending || incomplete}
        onClick={() => {
          patch.mutate({ job_models: storedValue() });
        }}
      >
        Save
      </button>
      <SettingsError error={patch.error} />
    </FormSection>
  );
}
