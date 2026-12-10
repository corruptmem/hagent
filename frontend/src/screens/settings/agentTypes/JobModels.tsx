import { useEffect, useRef, useState } from "react";
import { ModelSuggestions } from "../../../components/ModelSuggestions";
import { sameValue } from "../../../components/defaultsContext";
import { helpContent, helpId } from "../../../components/helpProps";
import { Icon } from "../../../components/ui";
import { JOB_TEXT, SETTINGS_SECTIONS as SECTION } from "../../../help";
import { EFFORTS } from "../../chat/modelChoice";
import {
  PROVIDERS,
  type DefaultJob,
  type ModelRef,
  type Provider,
  type ReasoningEffort,
  type ScopedSettings,
  type SettingValues,
} from "../../../api/types";
import { PROVIDER_NAMES, formatSetting, text } from "../model";
import { HiddenHelp, SettingCard } from "../parts";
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

type JobModel = ModelRef | "chat";
type Stored = SettingValues["job_models"];

/** The stored map with one new value (null: the default of the job). The
 * map holds only the jobs that differ from their default. */
function withJob(
  stored: Stored,
  defaults: Stored,
  job: DefaultJob,
  value: JobModel | null,
): NonNullable<Stored> | null {
  const merged = { ...stored, ...(value === null ? {} : { [job]: value }) };
  const changed = Object.fromEntries(
    Object.entries(merged).filter(
      ([name, model]) =>
        !(name === job && value === null) &&
        !sameModel(model, defaults?.[name as DefaultJob]),
    ),
  );
  return Object.keys(changed).length ? changed : null;
}

/** A missing effort and a null effort are the same. */
function sameModel(a: JobModel, b: JobModel | undefined): boolean {
  if (a === "chat" || !b || b === "chat") return a === (b ?? "chat");
  return sameValue(
    [a.provider, a.model, a.reasoning_effort ?? null],
    [b.provider, b.model, b.reasoning_effort ?? null],
  );
}

/** The default model of each job of a code agent (TASK-168). Each row
 * opens for a change in its place, and saves itself. */
export function JobModels({ data }: { data: ScopedSettings }) {
  const defaults = data.defaults.job_models;
  return (
    <SettingCard
      title={SECTION.jobModels.title}
      help={
        <>
          {SECTION.jobModels.intro} {helpContent(text("job_models"))}
        </>
      }
    >
      <div className="setting-table">
        <table className="data job-table" data-path="job_models">
          <thead>
            <tr>
              <th scope="col">Job</th>
              <th scope="col">Model</th>
              <th scope="col">Effort</th>
              <th scope="col">
                <span className="visually-hidden">Change</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {JOBS.map((job) => (
              <JobRow
                key={job}
                job={job}
                value={
                  data.settings.job_models?.[job] ?? defaults?.[job] ?? "chat"
                }
                defaultValue={defaults?.[job] ?? "chat"}
                defaults={defaults}
              />
            ))}
          </tbody>
        </table>
      </div>
      <HiddenHelp
        path="job_models"
        defaultText={formatSetting("job_models", defaults) ?? "the chat model"}
      />
    </SettingCard>
  );
}

function JobRow({
  job,
  value,
  defaultValue,
  defaults,
}: {
  job: DefaultJob;
  value: JobModel;
  defaultValue: JobModel;
  defaults: Stored;
}) {
  const [open, setOpen] = useState(false);
  const edit = useRef<HTMLButtonElement>(null);
  const wasOpen = useRef(false);
  // The focus returns to the edit button when the row closes.
  useEffect(() => {
    if (wasOpen.current && !open) edit.current?.focus();
    wasOpen.current = open;
  }, [open]);
  const { label, help } = JOB_TEXT[job];
  const effort = value === "chat" ? null : (value.reasoning_effort ?? null);
  return (
    <tr className={open ? "job-open" : undefined}>
      <th scope="row">
        {label}
        <span className="job-help">{help}</span>
      </th>
      {open ? (
        <td colSpan={3} className="job-edit">
          <JobEditor
            job={job}
            value={value}
            defaultValue={defaultValue}
            defaults={defaults}
            onClose={() => {
              setOpen(false);
            }}
          />
        </td>
      ) : (
        <>
          <td className="job-model">
            {value === "chat" ? (
              <span className="muted">Same as the chat model</span>
            ) : (
              <>
                <span className="model-provider">{value.provider}:</span>
                <code>{value.model}</code>
              </>
            )}
          </td>
          <td>
            <span
              className={effort === "high" ? "effort effort-high" : "effort"}
            >
              {effort ?? "Default"}
            </span>
          </td>
          <td className="col-remove">
            <button
              ref={edit}
              type="button"
              className="icon-button"
              aria-label={`Change the ${label} model`}
              aria-describedby={helpId("job_models")}
              title="Change"
              onClick={() => {
                setOpen(true);
              }}
            >
              <Icon name="edit" size={15} />
            </button>
          </td>
        </>
      )}
    </tr>
  );
}

function JobEditor({
  job,
  value,
  defaultValue,
  defaults,
  onClose,
}: {
  job: DefaultJob;
  value: JobModel;
  defaultValue: JobModel;
  defaults: Stored;
  onClose: () => void;
}) {
  const patch = usePatch();
  const first = useRef<HTMLSelectElement>(null);
  useEffect(() => {
    first.current?.focus();
  }, []);
  const [provider, setProvider] = useState<Provider | "chat">(
    value === "chat" ? "chat" : value.provider,
  );
  const [model, setModel] = useState(value === "chat" ? "" : value.model);
  const [effort, setEffort] = useState<ReasoningEffort | "">(
    value === "chat" ? "" : (value.reasoning_effort ?? ""),
  );
  const { label } = JOB_TEXT[job];
  const chat = provider === "chat";
  const next: JobModel = chat
    ? "chat"
    : { provider, model: model.trim(), reasoning_effort: effort || null };
  const ready =
    (next === "chat" || next.model !== "") && !sameModel(next, value);
  const send = (change: JobModel | null) => {
    patch.mutate(
      (stored) => ({
        job_models: withJob(stored.job_models, defaults, job, change),
      }),
      { onSuccess: onClose },
    );
  };
  const listId = `job-models-${job}`;
  const describedBy = helpId("job_models");
  return (
    <form
      aria-label={`${label} model`}
      onSubmit={(e) => {
        e.preventDefault();
        if (ready && !patch.isPending) send(next);
      }}
      onKeyDown={(e) => {
        if (e.key === "Escape") onClose();
      }}
    >
      <div className="model-fields">
        <select
          ref={first}
          aria-label="Provider"
          aria-describedby={describedBy}
          value={provider}
          onChange={(e) => {
            // A model ID of one provider is no model ID of another, so a
            // provider change clears the model and the effort.
            setProvider(e.target.value as Provider | "chat");
            setModel("");
            setEffort("");
          }}
        >
          <option value="chat">Chat model</option>
          {PROVIDERS.map((p) => (
            <option key={p} value={p}>
              {PROVIDER_NAMES[p]}
            </option>
          ))}
        </select>
        {chat ? null : (
          <>
            <input
              aria-label="Model"
              aria-describedby={describedBy}
              className="mono"
              list={listId}
              value={model}
              onChange={(e) => {
                setModel(e.target.value);
              }}
            />
            <ModelSuggestions id={listId} provider={provider} />
            <select
              aria-label="Effort"
              aria-describedby={describedBy}
              value={effort}
              onChange={(e) => {
                setEffort(e.target.value as ReasoningEffort | "");
              }}
            >
              <option value="">Default effort</option>
              {EFFORTS.map((e) => (
                <option key={e} value={e}>
                  {e}
                </option>
              ))}
            </select>
          </>
        )}
      </div>
      <SettingsError error={patch.error} />
      <div className="setting-actions">
        {sameModel(value, defaultValue) ? null : (
          <button
            type="button"
            disabled={patch.isPending}
            title={`Revert to the default (${formatSetting(`job_models.${job}`, defaultValue) ?? ""})`}
            onClick={() => {
              send(null);
            }}
          >
            <Icon name="revert" size={14} />
            Revert to default
          </button>
        )}
        <button type="button" disabled={patch.isPending} onClick={onClose}>
          Cancel
        </button>
        <button
          type="submit"
          className="primary"
          disabled={!ready || patch.isPending}
          aria-busy={patch.isPending}
        >
          Save
        </button>
      </div>
    </form>
  );
}
