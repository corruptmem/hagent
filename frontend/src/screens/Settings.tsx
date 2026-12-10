import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useSearch } from "@tanstack/react-router";
import { createContext, useContext, useState, type ReactNode } from "react";
import { ApiError, api } from "../api/client";
import { Diagnostics } from "./settings/Diagnostics";
import { ThemeSetting } from "./settings/ThemeSetting";
import {
  GENERAL,
  baseName,
  findScope,
  scopeView,
  scopedChanges,
  storedName,
} from "./settings/scopes";
import {
  cacheLifetimesQuery,
  haUsersQuery,
  keys,
  knowledgeSettingsQuery,
  knowledgeStatusQuery,
  librarySkillsQuery,
  sandboxQuery,
  settingsHistoryQuery,
  settingsQuery,
} from "../api/queries";
import {
  DECISION_PROVIDERS,
  PROVIDERS,
  type CacheLifetime,
  type CacheLifetimeEntry,
  type DecisionModelRef,
  type EmbeddingModel,
  type HaUser,
  type DefaultJob,
  type ModelLabel,
  type ModelTier,
  type PinNotifySettings,
  type ModelRef,
  type PriceOverride,
  type PromptName,
  type Provider,
  type ReasoningEffort,
  type CodeRetention,
  type PipelineRetention,
  type SandboxMemoryGuard,
  type SandboxLimits,
  type ScopedSettings,
  type SettingName,
  type SettingValues,
  type SettingsHistoryEntry,
  type SettingsResponse,
} from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { ModelSuggestions } from "../components/ModelSuggestions";
import { Toggletip } from "../components/Explain";
import {
  ChangeList,
  DefaultsProvider,
  FormSection,
} from "../components/defaults";
import { formatValue, sameValue } from "../components/defaultsContext";
import { Checkbox, Field, PromptField } from "../components/fields";
import { fieldProps, helpContent, helpId } from "../components/helpProps";
import { HelpText, Intro } from "../components/helpText";
import {
  DEFINITION_FIELDS,
  NOTES,
  SETTINGS_FIELDS,
  SETTINGS_SECTIONS as SECTION,
} from "../help";
import { EFFORTS } from "./chat/modelChoice";
import {
  Card,
  Dialog,
  EmptyState,
  Loading,
  PageHeader,
  SectionIndex,
  TableWrap,
  Tabs,
} from "../components/ui";
import { formatDate } from "../components/dateTime";
import { budgetsKey, budgetsTodayQuery } from "../api/usage";
import { StatusChip } from "../components/ui/StatusChip";

/** The help module entry of a settings field. */
function text(path: string) {
  const entry = SETTINGS_FIELDS[path];
  if (!entry) throw new Error(`no help text for ${path} in src/help.ts`);
  return entry;
}

const PROVIDER_NAMES: Record<Provider, string> = {
  openai: "OpenAI",
  openrouter: "OpenRouter",
  anthropic: "Anthropic",
};

/**
 * The settings area (design section 7.2). One tab holds the general
 * settings; each harness has a tab with its own settings (TASK-208.4). The
 * API gives the tabs (`scopes`), so the screen names no harness.
 */
export function Settings() {
  const settings = useQuery(settingsQuery());
  const { tab } = useSearch({ from: "/settings" });
  const [resetAll, setResetAll] = useState(false);
  const scope = settings.data ? findScope(settings.data, tab) : undefined;
  const view =
    settings.data && scope ? scopeView(settings.data, scope) : undefined;
  return (
    <section>
      <PageHeader title="Settings">
        {settings.data ? (
          <button
            type="button"
            onClick={() => {
              setResetAll(true);
            }}
          >
            Reset all settings
          </button>
        ) : null}
      </PageHeader>
      <Intro id="settings" />
      {/* The theme is a browser setting: it shows without the API data. */}
      {!view && (!tab || tab === GENERAL) ? <ThemeSetting /> : null}
      <ErrorMessage error={settings.error} />
      {settings.data && resetAll ? (
        <ResetAllDialog
          data={settings.data}
          onClose={() => {
            setResetAll(false);
          }}
        />
      ) : null}
      {settings.data && view ? (
        <>
          <Tabs label="Settings tabs">
            {settings.data.scopes.map((s) => (
              <Link
                key={s.scope}
                to="/settings"
                search={{ tab: s.scope }}
                className={s.scope === view.scope.scope ? "active" : undefined}
                aria-current={s.scope === view.scope.scope ? "page" : undefined}
              >
                {s.title}
              </Link>
            ))}
          </Tabs>
          <ViewContext.Provider value={view}>
            {view.scope.scope === GENERAL ? (
              <GeneralTab data={view} raw={settings.data} />
            ) : (
              <HarnessSettings key={view.scope.scope} data={view} />
            )}
          </ViewContext.Provider>
        </>
      ) : settings.isPending ? (
        <Loading />
      ) : null}
    </section>
  );
}

/** The general tab: the provider keys and provider settings, and the
 * settings of the app and the screen that belong to no harness. */
function GeneralTab({
  data,
  raw,
}: {
  data: ScopedSettings;
  raw: SettingsResponse;
}) {
  return (
    <>
      <ThemeSetting />
      <SectionIndex label="Sections of the general settings">
        <SettingsDefaults data={data}>
          <ApiKeys data={data} />
          <Embedding />
          <Budgets key={budgetKey(data)} data={data} />
          <PinNotify
            key={JSON.stringify(data.settings.pin_notify)}
            data={data}
          />
          <Prices
            key={JSON.stringify([
              data.settings.price_overrides,
              data.settings.genai_prices_auto_update,
            ])}
            data={data}
          />
          <ModelLabels
            key={JSON.stringify(data.settings.model_labels ?? null)}
            data={data}
          />
          <PromptCache
            key={JSON.stringify([
              data.settings.cache_lifetime_overrides,
              data.settings.openrouter_anthropic_first_party,
            ])}
            data={data}
          />
          <OutputLimits
            key={JSON.stringify([
              data.settings.anthropic_max_output_tokens,
              data.settings.compaction_max_output_tokens,
            ])}
            data={data}
          />
          <DatabaseWarning
            key={JSON.stringify(data.settings.database_warning_mb ?? null)}
            data={data}
          />
          <MemoryGuard
            key={JSON.stringify(data.settings.sandbox_memory_guard ?? null)}
            data={data}
          />
          <Diagnostics>
            <StallThreshold
              key={JSON.stringify(data.settings.stall_threshold_ms ?? null)}
              data={data}
            />
          </Diagnostics>
          <SettingsHistory data={raw} />
        </SettingsDefaults>
      </SectionIndex>
    </>
  );
}

/** The tab of one harness: only the settings that its descriptor names.
 * A section with no setting of the harness shows nothing. */
function HarnessSettings({ data }: { data: ScopedSettings }) {
  return (
    <SectionIndex label={`Sections of the ${data.scope.title} settings`}>
      <SettingsDefaults data={data}>
        <Budgets key={budgetKey(data)} data={data} />
        <AgentModels key={agentsKey(data)} data={data} />
        <JobModels
          key={JSON.stringify(data.settings.job_models ?? null)}
          data={data}
        />
        <DecisionModels
          key={JSON.stringify(data.settings.decision_models)}
          data={data}
        />
        <PromptSettings
          key={JSON.stringify([
            data.settings.review_prompt,
            data.settings.summary_instructions,
          ])}
          data={data}
        />
        <PromptCache
          key={JSON.stringify(data.settings.default_cache_lifetime)}
          data={data}
        />
        <WorkspaceQuota
          key={JSON.stringify([
            data.settings.workspace_quota_mb,
            data.settings.workspace_max_entries,
            data.settings.tool_result_threshold_chars,
            data.settings.tool_result_retention_days,
          ])}
          data={data}
        />
        <SandboxSettings
          key={JSON.stringify([
            data.settings.sandbox_limits,
            data.settings.sandbox_min_free_disk_mb,
            data.settings.rule_backtest_cases,
            data.settings.rule_backtest_seconds,
          ])}
          data={data}
        />
        <RetentionSettings
          key={JSON.stringify([
            data.settings.code_retention ?? null,
            data.settings.pipeline_retention ?? null,
          ])}
          data={data}
        />
      </SettingsDefaults>
    </SectionIndex>
  );
}

/** The view of the open tab, for `usePatch`. */
const ViewContext = createContext<ScopedSettings | null>(null);

/** True when the open tab holds the setting `name`. */
function has(data: ScopedSettings, name: SettingName): boolean {
  return data.names.includes(name);
}

/** True when the open tab holds one of `names`. */
function hasAny(data: ScopedSettings, names: readonly SettingName[]): boolean {
  return names.some((n) => has(data, n));
}

/** The paths of `paths` whose setting the open tab holds. */
function inScope(data: ScopedSettings, paths: readonly string[]): string[] {
  return paths.filter((p) => has(data, p.split(".")[0] as SettingName));
}

function budgetKey(data: ScopedSettings): string {
  return JSON.stringify([
    data.settings.daily_budget_usd,
    data.settings.agent_daily_budget_usd,
    data.settings.no_agent_daily_budget_usd,
    data.settings.low_credit_threshold_usd,
  ]);
}

function agentsKey(data: ScopedSettings): string {
  return JSON.stringify([
    data.settings.repo_git_warning_mb,
    data.settings.commit_reminder_hours,
    data.settings.refusal_fallback_model,
    data.settings.allowed_models,
    data.settings.library_skills_default,
  ]);
}

/**
 * Settings that inherit a built-in text when they are `null`. Such a
 * setting is modified when its stored value is not `null`.
 */
const INHERITED: readonly SettingName[] = [
  "review_prompt",
  "summary_instructions",
];

/** Each setting with its value in use: the stored value or the default. */
function effective(data: ScopedSettings): SettingValues {
  const out = { ...data.settings };
  for (const name of data.names) {
    if (
      (out[name] === null || out[name] === undefined) &&
      !INHERITED.includes(name)
    ) {
      (out as Record<string, unknown>)[name] = data.defaults[name];
    }
  }
  // TASK-168: a job that the stored map does not name keeps its default.
  if (data.settings.job_models && data.defaults.job_models) {
    out.job_models = {
      ...data.defaults.job_models,
      ...data.settings.job_models,
    };
  }
  return out;
}

function count(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** The defaults for the marks: an inherited text has the default `null`. */
function markDefaults(data: ScopedSettings): SettingValues {
  const out = { ...data.defaults };
  for (const name of INHERITED) {
    (out as Record<string, unknown>)[name] = null;
  }
  return out;
}

/** The text of a setting value in help texts and dialogs. */
function formatSetting(path: string, value: unknown): string | undefined {
  if ((INHERITED as readonly string[]).includes(path) && value === null)
    return "the built-in text";
  if (path === "embedding")
    return value ? undefined : "none (keyword search only)";
  if (path === "price_overrides" && value && typeof value === "object")
    return Object.keys(value).length
      ? count(Object.keys(value).length, "override", "overrides")
      : "no overrides";
  if (path === "model_labels" && value && typeof value === "object")
    return Object.keys(value).length
      ? count(Object.keys(value).length, "label", "labels")
      : "no labels";
  if (path === "default_cache_lifetime" && value === null)
    return "the provider default";
  if (path === "cache_lifetime_overrides" && value && typeof value === "object")
    return Object.keys(value).length
      ? count(Object.keys(value).length, "override", "overrides")
      : "the built-in table";
  if (path === "refusal_fallback_model") {
    if (value === "off") return "off";
    if (value && typeof value === "object") {
      const m = value as DecisionModelRef;
      return `${m.provider}:${m.model}`;
    }
  }
  if (path === "job_models" && value && typeof value === "object") {
    const groups = new Map<string, number>();
    for (const one of Object.values(value as Record<string, unknown>)) {
      const label =
        one === "chat" ? "the chat model" : jobModelText(one as ModelRef);
      groups.set(label, (groups.get(label) ?? 0) + 1);
    }
    return [...groups]
      .map(([label, n]) => `${label} for ${count(n, "job", "jobs")}`)
      .join("; ");
  }
  if (path.startsWith("job_models.")) {
    if (value === "chat") return "the chat model";
    if (value && typeof value === "object")
      return jobModelText(value as ModelRef);
  }
  if (path === "allowed_models" && Array.isArray(value))
    return (value as string[]).join(", ");
  if (path === "pin_notify.users" && Array.isArray(value))
    return value.length ? count(value.length, "user", "users") : "none";
  if (path === "pin_notify.services" && Array.isArray(value))
    return value.length
      ? (value as string[]).map((s) => `notify.${s}`).join(", ")
      : "none";
  if (path === "library_skills_default" && Array.isArray(value))
    return value.length ? count(value.length, "skill", "skills") : "none";
  if (path === "decision_models" && Array.isArray(value))
    return value.length
      ? (value as ModelRef[]).map((m) => `${m.provider}:${m.model}`).join(", ")
      : "built-in list only";
  return undefined;
}

const UNDO_NOTE = NOTES.settingsUndo;

/**
 * The defaults context of the settings screen. A field reset sends `null`
 * for each setting that returns fully to its default, and the new value
 * for a setting that keeps other changed parts.
 */
function SettingsDefaults({
  data,
  children,
}: {
  data: ScopedSettings;
  children: ReactNode;
}) {
  const client = useQueryClient();
  const reset = useMutation({
    mutationFn: async (next: SettingValues) => {
      const names = data.names.filter(
        (n) => !sameValue(next[n], effective(data)[n]),
      );
      const marks = markDefaults(data);
      const whole = names.filter((n) => sameValue(next[n], marks[n]));
      if (whole.length === names.length) {
        return api.resetSettings({
          settings: names.map((n) => storedName(data.scope, n)),
        });
      }
      return api.patchSettings(
        scopedChanges(
          data,
          Object.fromEntries(
            names.map((n) => [n, whole.includes(n) ? null : next[n]]),
          ),
        ),
      );
    },
    onSuccess: async (result) => {
      await settingsSaved(client, result);
    },
  });
  return (
    <DefaultsProvider
      source={{
        values: effective(data),
        defaults: markDefaults(data),
        apply: async (_paths, next) => {
          await reset.mutateAsync(next as SettingValues);
        },
        format: formatSetting,
        note: UNDO_NOTE,
        busy: reset.isPending,
      }}
    >
      {children}
    </DefaultsProvider>
  );
}

/** Put a saved settings response in the query cache. Fetch the history
 * and the budgets again: the budgets hold the credit line, and its "low"
 * state follows the threshold and the OpenRouter key. */
async function settingsSaved(
  client: ReturnType<typeof useQueryClient>,
  result: SettingsResponse,
) {
  client.setQueryData(keys.settings, result);
  await client.invalidateQueries({ queryKey: keys.settingsHistory });
  await client.invalidateQueries({ queryKey: budgetsKey });
}

/** Save a settings change of the open tab and put the response in the
 * query cache. A name that the tab does not hold is left out. */
function usePatch() {
  const client = useQueryClient();
  const view = useContext(ViewContext);
  return useMutation({
    mutationFn: (changes: Partial<SettingValues>) => {
      if (!view) throw new Error("no settings tab");
      return api.patchSettings(scopedChanges(view, changes));
    },
    onSuccess: async (data) => {
      await settingsSaved(client, data);
    },
  });
}

/** An error, with the field list of `settings_invalid`. */
function SettingsError({ error }: { error: unknown }) {
  if (
    error instanceof ApiError &&
    error.code === "settings_invalid" &&
    Array.isArray(error.details)
  ) {
    const details = error.details as { loc: unknown[]; msg: string }[];
    return (
      <div className="error-box" role="alert">
        <p>The settings are not valid:</p>
        <ul>
          {details.map((d, i) => (
            <li key={i}>
              <code>{d.loc.join(".")}</code>: {d.msg}
            </li>
          ))}
        </ul>
      </div>
    );
  }
  return <ErrorMessage error={error} />;
}

// --------------------------------------------------------------- API keys

const SOURCE_TEXT = {
  settings: "set here",
  environment: "from the environment variable",
  options: "from the app options",
} as const;

function ApiKeys({ data }: { data: ScopedSettings }) {
  return (
    <fieldset>
      <legend>
        {SECTION.keys.title}{" "}
        <Toggletip name={SECTION.keys.title}>{SECTION.keys.intro}</Toggletip>
      </legend>
      {PROVIDERS.map((provider) => (
        <ApiKey key={provider} provider={provider} data={data} />
      ))}
    </fieldset>
  );
}

function ApiKey({
  provider,
  data,
}: {
  provider: Provider;
  data: ScopedSettings;
}) {
  const client = useQueryClient();
  const info = data.keys[provider];
  const [value, setValue] = useState("");
  const onSuccess = (result: SettingsResponse) => {
    client.setQueryData(keys.settings, result);
    setValue("");
    // The credit line depends on the OpenRouter key.
    void client.invalidateQueries({ queryKey: budgetsKey });
  };
  const save = useMutation({
    mutationFn: () => api.setKey(provider, value.trim()),
    onSuccess,
  });
  const remove = useMutation({
    mutationFn: () => api.deleteKey(provider),
    onSuccess,
  });
  const [confirmRemove, setConfirmRemove] = useState(false);
  const label = PROVIDER_NAMES[provider];
  const keyPath = `api_key.${provider}`;
  const modified = info.source === "settings";
  const defaultText =
    info.default_source === "environment"
      ? "the key from the environment variable"
      : info.default_source === "options"
        ? "the key from the app options"
        : "no key";
  return (
    <form
      className={modified ? "field key is-modified" : "field key"}
      aria-label={`${label} API key`}
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <div className="field-label">
        <label htmlFor={`key-${provider}`}>{text(keyPath).label}</label>
        <Toggletip name={text(keyPath).label}>
          {helpContent(text(keyPath))}
        </Toggletip>
        {modified ? (
          <span className="badge info modified-mark">Modified</span>
        ) : null}
      </div>
      <p data-testid={`key-status-${provider}`}>
        {info.set ? (
          <>
            Key {info.hint ? <code>{info.hint}</code> : "(hidden)"}{" "}
            <span className="muted">
              {info.source ? SOURCE_TEXT[info.source] : ""}
            </span>
          </>
        ) : (
          <span className="muted">No key</span>
        )}
      </p>
      <div className="row">
        <input
          id={`key-${provider}`}
          type="password"
          autoComplete="off"
          aria-describedby={helpId(keyPath)}
          placeholder={info.set ? "Enter a new key" : "Enter the key"}
          value={value}
          onChange={(e) => {
            setValue(e.target.value);
          }}
        />
        <button
          type="submit"
          className="primary"
          disabled={!value.trim() || save.isPending}
          aria-busy={save.isPending}
        >
          Save key
        </button>
        {modified ? (
          <button
            type="button"
            onClick={() => {
              setConfirmRemove(true);
            }}
          >
            Remove key
          </button>
        ) : null}
      </div>
      <small className="help" id={helpId(keyPath)}>
        <span className="visually-hidden">{helpContent(text(keyPath))}</span>{" "}
        Default: {defaultText}.
      </small>
      <ErrorMessage error={save.error ?? remove.error} />
      {confirmRemove ? (
        <Dialog
          label={`Remove the ${label} key`}
          onClose={() => {
            setConfirmRemove(false);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setConfirmRemove(false);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className="primary"
                disabled={remove.isPending}
                aria-busy={remove.isPending}
                onClick={() => {
                  remove.mutate(undefined, {
                    onSettled: () => {
                      setConfirmRemove(false);
                    },
                  });
                }}
              >
                Remove key
              </button>
            </>
          }
        >
          <p>
            The app deletes the {label} key set here. It then uses {defaultText}
            . The settings history records the change, but a restore does not
            bring the key back.
          </p>
        </Dialog>
      ) : null}
    </form>
  );
}

// -------------------------------------------------------------- embedding

function Embedding() {
  const client = useQueryClient();
  const current = useQuery(knowledgeSettingsQuery());
  const status = useQuery(knowledgeStatusQuery());
  if (current.error) return <ErrorMessage error={current.error} />;
  if (!current.data) return null;
  return (
    <EmbeddingForm
      key={JSON.stringify(current.data.embedding)}
      current={current.data.embedding}
      status={status.data}
      onSaved={async () => {
        await client.invalidateQueries({ queryKey: keys.knowledge });
      }}
    />
  );
}

function EmbeddingForm({
  current,
  status,
  onSaved,
}: {
  current: EmbeddingModel | null;
  status: { search_mode: string; pending_embeddings: number } | undefined;
  onSaved: () => Promise<void>;
}) {
  const [provider, setProvider] = useState<Provider>(
    current?.provider ?? "openai",
  );
  const [model, setModel] = useState(current?.model ?? "");
  const [dimensions, setDimensions] = useState(
    current?.dimensions ? String(current.dimensions) : "",
  );
  const draft: EmbeddingModel | null = model.trim()
    ? {
        provider,
        model: model.trim(),
        ...(dimensions ? { dimensions: Number(dimensions) } : {}),
      }
    : null;
  const changed =
    draft !== null &&
    (draft.provider !== current?.provider ||
      draft.model !== current.model ||
      (draft.dimensions ?? null) !== (current.dimensions ?? null));
  const save = useMutation({
    mutationFn: (value: EmbeddingModel | null) => api.setEmbedding(value),
    onSuccess: onSaved,
  });

  return (
    <DefaultsProvider
      source={{
        values: { embedding: current },
        defaults: { embedding: null },
        apply: async () => {
          await save.mutateAsync(null);
        },
        format: formatSetting,
        note: NOTES.embeddingReset,
        busy: save.isPending,
      }}
    >
      <FormSection
        legend={SECTION.embedding.title}
        help={SECTION.embedding.intro}
        paths={["embedding"]}
      >
        <Field path="embedding" {...fieldProps(text("embedding"))}>
          <p data-path="embedding">
            Current:{" "}
            {current ? (
              <code>
                {current.provider} · {current.model}
                {current.dimensions
                  ? ` · ${current.dimensions} dimensions`
                  : ""}
              </code>
            ) : (
              <span className="muted">none (keyword search only)</span>
            )}
            {status ? (
              <span className="muted">
                {" "}
                · search: {status.search_mode} · {status.pending_embeddings}{" "}
                texts wait for a vector
              </span>
            ) : null}
          </p>
        </Field>
        <div className="row">
          <div className="field">
            <label htmlFor="embedding-provider">
              {text("embedding.provider").label}
            </label>
            <select
              id="embedding-provider"
              aria-describedby={`${helpId("embedding.provider")} ${helpId("embedding")}`}
              value={provider}
              onChange={(e) => {
                setProvider(e.target.value as Provider);
              }}
            >
              {DECISION_PROVIDERS.map((p) => (
                <option key={p} value={p}>
                  {PROVIDER_NAMES[p]}
                </option>
              ))}
            </select>
            <HelpText
              path="embedding.provider"
              text={text("embedding.provider")}
            />
          </div>
          <div className="field">
            <label htmlFor="embedding-model">
              {text("embedding.model").label}
            </label>
            <input
              id="embedding-model"
              aria-describedby={`${helpId("embedding.model")} ${helpId("embedding")}`}
              placeholder="text-embedding-3-small"
              value={model}
              onChange={(e) => {
                setModel(e.target.value);
              }}
            />
            <HelpText path="embedding.model" text={text("embedding.model")} />
          </div>
          <div className="field">
            <label htmlFor="embedding-dimensions">
              {text("embedding.dimensions").label}
            </label>
            <input
              id="embedding-dimensions"
              aria-describedby={`${helpId("embedding.dimensions")} ${helpId("embedding")}`}
              type="number"
              min={1}
              placeholder="Model default"
              value={dimensions}
              onChange={(e) => {
                setDimensions(e.target.value);
              }}
            />
            <HelpText
              path="embedding.dimensions"
              text={text("embedding.dimensions")}
            />
          </div>
        </div>
        {changed ? (
          <div className="warning-box" role="note">
            <p>{NOTES.embeddingSends(PROVIDER_NAMES[provider])}</p>
            <p>{NOTES.embeddingReindex}</p>
          </div>
        ) : null}
        <ErrorMessage error={save.error} />
        <button
          type="button"
          className="primary"
          disabled={!changed || save.isPending}
          aria-busy={save.isPending}
          onClick={() => {
            save.mutate(draft);
          }}
        >
          Save and re-index
        </button>{" "}
        {current ? (
          <button
            type="button"
            onClick={() => {
              save.mutate(null);
            }}
          >
            Turn off vector search
          </button>
        ) : null}
      </FormSection>
    </DefaultsProvider>
  );
}

// ---------------------------------------------------------------- budgets

function numberText(value: number | null): string {
  return value === null ? "" : String(value);
}

/** The budget fields of the tabs, in display order. */
const BUDGET_FIELDS: readonly SettingName[] = [
  "daily_budget_usd",
  "agent_daily_budget_usd",
  "no_agent_daily_budget_usd",
  "low_credit_threshold_usd",
];

/** The budgets of the open tab: the budgets of a harness, or the budget of
 * the calls of no agent and the credit warning. */
function Budgets({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const fields = BUDGET_FIELDS.filter((n) => has(data, n));
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      fields.map((n) => [n, numberText(data.settings[n] as number | null)]),
    ),
  );
  if (!fields.length) return null;
  const toValue = (text: string | undefined) =>
    text?.trim() ? Number(text) : null;
  return (
    <FormSection
      legend={SECTION.budgets.title}
      help={SECTION.budgets.intro}
      paths={fields}
    >
      <div className="row">
        {fields.map((name) => (
          <Field key={name} path={name} {...fieldProps(text(name))}>
            <input
              id={name}
              aria-describedby={helpId(name)}
              type="number"
              min={0}
              step="0.01"
              placeholder={numberText(data.defaults[name] as number | null)}
              value={values[name] ?? ""}
              onChange={(e) => {
                const value = e.target.value;
                setValues((old) => ({ ...old, [name]: value }));
              }}
            />
          </Field>
        ))}
      </div>
      {has(data, "low_credit_threshold_usd") ? <CreditBalance /> : null}
      <SettingsError error={patch.error} />
      <button
        type="button"
        className="primary"
        disabled={patch.isPending}
        aria-busy={patch.isPending}
        onClick={() => {
          patch.mutate(
            Object.fromEntries(fields.map((n) => [n, toValue(values[n])])),
          );
        }}
      >
        Save budgets
      </button>
    </FormSection>
  );
}

/** The output token limits of the Anthropic requests (TASK-195). */
const OUTPUT_LIMIT_FIELDS: readonly SettingName[] = [
  "anthropic_max_output_tokens",
  "compaction_max_output_tokens",
];

function OutputLimits({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const fields = OUTPUT_LIMIT_FIELDS.filter((n) => has(data, n));
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      fields.map((n) => [
        n,
        numberText((data.settings[n] as number | null | undefined) ?? null),
      ]),
    ),
  );
  if (!fields.length) return null;
  const toValue = (text: string | undefined) =>
    text?.trim() ? Number(text) : null;
  return (
    <FormSection
      legend={SECTION.outputLimits.title}
      help={SECTION.outputLimits.intro}
      paths={fields}
    >
      <div className="row">
        {fields.map((name) => (
          <Field key={name} path={name} {...fieldProps(text(name))}>
            <input
              id={name}
              aria-describedby={helpId(name)}
              type="number"
              min={1024}
              max={128000}
              step="1"
              placeholder={numberText(
                (data.defaults[name] as number | null | undefined) ?? null,
              )}
              value={values[name] ?? ""}
              onChange={(e) => {
                const value = e.target.value;
                setValues((old) => ({ ...old, [name]: value }));
              }}
            />
          </Field>
        ))}
      </div>
      <SettingsError error={patch.error} />
      <button
        type="button"
        className="primary"
        disabled={patch.isPending}
        aria-busy={patch.isPending}
        onClick={() => {
          patch.mutate(
            Object.fromEntries(fields.map((n) => [n, toValue(values[n])])),
          );
        }}
      >
        Save output limits
      </button>
    </FormSection>
  );
}

/** The OpenRouter credit balance (TASK-186). Nothing without a key. */
function CreditBalance() {
  const budgets = useQuery(budgetsTodayQuery());
  const credit = budgets.data?.credit;
  if (!credit) return null;
  const text =
    credit.balance_usd === null
      ? "not read yet"
      : `${credit.balance_usd.toFixed(2)} USD`;
  return (
    <p className="muted" role="status">
      OpenRouter credit: {text}{" "}
      {credit.low ? <StatusChip tone="warning">low</StatusChip> : null}
      {credit.error ? ` (last read failed: ${credit.error})` : ""}
    </p>
  );
}

// ------------------------------------------------------------- workspaces

function WorkspaceQuota({ data }: { data: ScopedSettings }) {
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

// ------------------------------------------------------------ retention

/** One retention setting: its name, its fields with their bounds, and the
 * text of its section. */
interface RetentionSpec {
  name: "code_retention" | "pipeline_retention" | "sandbox_memory_guard";
  fields: readonly [string, number, number][];
  section: { title: string; intro: string };
  /** The text of the save button. Empty: "Save retention". */
  save?: string;
}

const RETENTION_SPECS: readonly RetentionSpec[] = [
  {
    // TASK-66.16: the audit and trace rows of code agents.
    name: "code_retention",
    fields: [
      ["audit_read_days", 1, 3660],
      ["audit_reads_per_agent", 1000, 100000000],
      ["turn_days", 2, 3660],
      ["turns_per_agent", 100, 10000000],
      ["trace_days", 1, 3660],
      ["shadow_write_days", 2, 3660],
    ] satisfies readonly [keyof CodeRetention, number, number][],
    section: SECTION.retention,
  },
  {
    // TASK-219: the turns of pipeline agents.
    name: "pipeline_retention",
    fields: [
      ["turn_days", 1, 3660],
      ["turns_per_agent", 10, 10000000],
    ] satisfies readonly [keyof PipelineRetention, number, number][],
    section: SECTION.pipelineRetention,
  },
];

/** The host memory guard of the general tab (TASK-189). It has the shape of
 * a retention setting: an object of numbers, each empty field null. */
const MEMORY_GUARD_SPEC: RetentionSpec = {
  name: "sandbox_memory_guard",
  fields: [
    ["min_available_mb", 0, 1000000],
    ["pressure_percent", 0, 100],
  ] satisfies readonly [keyof SandboxMemoryGuard, number, number][],
  section: SECTION.memoryGuard,
  save: "Save memory guard",
};

function MemoryGuard({ data }: { data: ScopedSettings }) {
  return has(data, MEMORY_GUARD_SPEC.name) ? (
    <RetentionForm data={data} spec={MEMORY_GUARD_SPEC} />
  ) : null;
}

/** The retention setting of the open tab (TASK-66.16, TASK-219). Each empty
 * field keeps its built-in default. */
function RetentionSettings({ data }: { data: ScopedSettings }) {
  const spec = RETENTION_SPECS.find((s) => has(data, s.name));
  return spec ? <RetentionForm data={data} spec={spec} /> : null;
}

function RetentionForm({
  data,
  spec,
}: {
  data: ScopedSettings;
  spec: RetentionSpec;
}) {
  const patch = usePatch();
  const stored = data.settings[spec.name] as Record<
    string,
    number | null
  > | null;
  const defaults = data.defaults[spec.name] as Record<string, number> | null;
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      spec.fields.map(([name]) => [name, numberText(stored?.[name] ?? null)]),
    ),
  );
  const paths = spec.fields.map(([name]) => `${spec.name}.${name}`);
  const save = () => {
    const entered = spec.fields.map(([name]) => values[name]?.trim() ?? "");
    // Each empty field is null: the built-in default applies.
    const next = entered.every((v) => v === "")
      ? null
      : Object.fromEntries(
          spec.fields.map(([name], i) => [
            name,
            entered[i] ? Number(entered[i]) : null,
          ]),
        );
    patch.mutate({ [spec.name]: next });
  };
  return (
    <FormSection
      legend={spec.section.title}
      help={spec.section.intro}
      paths={paths}
    >
      {spec.fields.map(([name, min, max]) => {
        const path = `${spec.name}.${name}`;
        return (
          <Field key={name} path={path} {...fieldProps(text(path))}>
            <input
              id={path}
              aria-describedby={helpId(path)}
              type="number"
              min={min}
              max={max}
              step="1"
              placeholder={String(defaults?.[name] ?? "")}
              value={values[name] ?? ""}
              onChange={(e) => {
                const value = e.target.value;
                setValues((old) => ({ ...old, [name]: value }));
              }}
            />
          </Field>
        );
      })}
      <SettingsError error={patch.error} />
      <button
        type="button"
        className="primary"
        disabled={patch.isPending}
        aria-busy={patch.isPending}
        onClick={save}
      >
        {spec.save ?? "Save retention"}
      </button>
    </FormSection>
  );
}

/** The database size warning of the general tab (TASK-219). */
function DatabaseWarning({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const [value, setValue] = useState(() =>
    numberText(data.settings.database_warning_mb ?? null),
  );
  if (!has(data, "database_warning_mb")) return null;
  const path = "database_warning_mb";
  return (
    <FormSection
      legend={SECTION.database.title}
      help={SECTION.database.intro}
      paths={[path]}
    >
      <Field path={path} {...fieldProps(text(path))}>
        <input
          id={path}
          aria-describedby={helpId(path)}
          type="number"
          min={0}
          step="1"
          placeholder={numberText(data.defaults.database_warning_mb ?? null)}
          value={value}
          onChange={(e) => {
            setValue(e.target.value);
          }}
        />
      </Field>
      <SettingsError error={patch.error} />
      <button
        type="button"
        className="primary"
        disabled={patch.isPending}
        aria-busy={patch.isPending}
        onClick={() => {
          patch.mutate({
            database_warning_mb: value.trim() ? Number(value) : null,
          });
        }}
      >
        Save warning
      </button>
    </FormSection>
  );
}

/** The stall threshold of the app in ms (TASK-231.1), in the
 * Troubleshooting section. */
function StallThreshold({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const [value, setValue] = useState(() =>
    numberText(data.settings.stall_threshold_ms ?? null),
  );
  if (!has(data, "stall_threshold_ms")) return null;
  const path = "stall_threshold_ms";
  return (
    <>
      <Field path={path} {...fieldProps(text(path))}>
        <input
          id={path}
          aria-describedby={helpId(path)}
          type="number"
          min={500}
          max={60000}
          step="1"
          placeholder={numberText(data.defaults.stall_threshold_ms ?? null)}
          value={value}
          onChange={(e) => {
            setValue(e.target.value);
          }}
        />
      </Field>
      <SettingsError error={patch.error} />
      <button
        type="button"
        className="primary"
        disabled={patch.isPending}
        aria-busy={patch.isPending}
        onClick={() => {
          patch.mutate({
            stall_threshold_ms: value.trim() ? Number(value) : null,
          });
        }}
      >
        Save threshold
      </button>
    </>
  );
}

// ---------------------------------------------------------------- sandbox

const SANDBOX_LIMITS: readonly [keyof SandboxLimits, number, number][] = [
  ["cpu_seconds", 1, 600],
  ["wall_seconds", 1, 600],
  ["memory_mb", 256, 8192],
  ["processes", 1, 1024],
  ["run_memory_mb", 256, 32768],
  ["output_kb", 1, 1024],
  ["runs_per_turn", 1, 10000],
];

/** The result of the start-up probe of the sandbox, with a new probe. */
function SandboxStatusView() {
  const client = useQueryClient();
  const status = useQuery(sandboxQuery());
  const probe = useMutation({
    mutationFn: api.probeSandbox,
    onSuccess: (data) => {
      client.setQueryData(keys.sandbox, data);
    },
  });
  const data = status.data;
  return (
    <div className="sandbox-status">
      <p role="status" aria-label="Sandbox status">
        {data
          ? data.available
            ? `The sandbox works (${data.mode === "isolated_uid" ? "one user per workspace" : "same user as the app"}).`
            : `The sandbox does not work on this system: ${data.reason ?? "unknown reason"}. Agents with the sandbox tool group get this message when they call sandbox.run.`
          : status.isPending
            ? "Checking the sandbox."
            : "The sandbox status is not available."}
        {data?.checked_at ? ` Checked ${data.checked_at}.` : ""}
      </p>
      <ErrorMessage error={probe.error} />
      <button
        type="button"
        disabled={probe.isPending}
        aria-busy={probe.isPending}
        onClick={() => {
          probe.mutate();
        }}
      >
        Check the sandbox again
      </button>
    </div>
  );
}

function SandboxSettings({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const stored = data.settings.sandbox_limits;
  const defaults = data.defaults.sandbox_limits;
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(
      SANDBOX_LIMITS.map(([name]) => [
        name,
        numberText(stored?.[name] ?? null),
      ]),
    ),
  );
  const [disk, setDisk] = useState(
    numberText(data.settings.sandbox_min_free_disk_mb),
  );
  const [ruleCases, setRuleCases] = useState(
    numberText(data.settings.rule_backtest_cases),
  );
  const [ruleSeconds, setRuleSeconds] = useState(
    numberText(data.settings.rule_backtest_seconds),
  );
  const save = () => {
    const entered = SANDBOX_LIMITS.map(([name]) => values[name]?.trim() ?? "");
    // A full object: an empty field takes the default value.
    const next = entered.every((v) => v === "")
      ? null
      : (Object.fromEntries(
          SANDBOX_LIMITS.map(([name], i) => [
            name,
            entered[i] ? Number(entered[i]) : (defaults?.[name] ?? null),
          ]),
        ) as unknown as SandboxLimits<number | null>);
    patch.mutate({
      sandbox_limits: next,
      sandbox_min_free_disk_mb: disk.trim() ? Number(disk) : null,
      rule_backtest_cases: ruleCases.trim() ? Number(ruleCases) : null,
      rule_backtest_seconds: ruleSeconds.trim() ? Number(ruleSeconds) : null,
    });
  };
  const paths = inScope(data, [
    ...SANDBOX_LIMITS.map(([name]) => `sandbox_limits.${name}`),
    "sandbox_min_free_disk_mb",
    "rule_backtest_cases",
    "rule_backtest_seconds",
  ]);
  if (!paths.length) return null;
  const backtest = (
    [
      ["rule_backtest_cases", 1, 1000, ruleCases, setRuleCases],
      ["rule_backtest_seconds", 10, 3600, ruleSeconds, setRuleSeconds],
    ] as const
  ).filter(([path]) => has(data, path));
  return (
    <FormSection
      legend={SECTION.sandbox.title}
      help={SECTION.sandbox.intro}
      paths={paths}
    >
      <SandboxStatusView />
      {(has(data, "sandbox_limits") ? SANDBOX_LIMITS : []).map(
        ([name, min, max]) => {
          const path = `sandbox_limits.${name}`;
          return (
            <Field key={name} path={path} {...fieldProps(text(path))}>
              <input
                id={path}
                aria-describedby={helpId(path)}
                type="number"
                min={min}
                max={max}
                step="1"
                placeholder={String(defaults?.[name] ?? "")}
                value={values[name] ?? ""}
                onChange={(e) => {
                  const value = e.target.value;
                  setValues((old) => ({ ...old, [name]: value }));
                }}
              />
            </Field>
          );
        },
      )}
      {has(data, "sandbox_min_free_disk_mb") ? (
        <Field
          path="sandbox_min_free_disk_mb"
          {...fieldProps(text("sandbox_min_free_disk_mb"))}
        >
          <input
            id="sandbox_min_free_disk_mb"
            aria-describedby={helpId("sandbox_min_free_disk_mb")}
            type="number"
            min={100}
            max={1000000}
            step="1"
            placeholder={String(data.defaults.sandbox_min_free_disk_mb ?? "")}
            value={disk}
            onChange={(e) => {
              setDisk(e.target.value);
            }}
          />
        </Field>
      ) : null}
      {backtest.map(([path, min, max, value, setValue]) => (
        <Field key={path} path={path} {...fieldProps(text(path))}>
          <input
            id={path}
            aria-describedby={helpId(path)}
            type="number"
            min={min}
            max={max}
            step="1"
            placeholder={String(data.defaults[path] ?? "")}
            value={value}
            onChange={(e) => {
              setValue(e.target.value);
            }}
          />
        </Field>
      ))}
      <SettingsError error={patch.error} />
      <button
        type="button"
        className="primary"
        disabled={patch.isPending}
        aria-busy={patch.isPending}
        onClick={save}
      >
        Save sandbox limits
      </button>
    </FormSection>
  );
}

// ------------------------------------------------------------ user lists

function splitList(text: string): string[] {
  return text
    .split(/[\s,]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function userLabel(user: HaUser): string {
  const parts = [user.username, user.is_admin ? "administrator" : null].filter(
    Boolean,
  );
  return parts.length ? `${user.name} (${parts.join(", ")})` : user.name;
}

// ------------------------------------------------------------- pin notices

/** Who gets a notice of a new pin of a code agent (TASK-158). */
function PinNotify({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const users = useQuery(haUsersQuery());
  const stored = data.settings.pin_notify ?? data.defaults.pin_notify;
  const [checked, setChecked] = useState<string[]>(stored?.users ?? []);
  const [services, setServices] = useState(
    (stored?.services ?? []).map((s) => `notify.${s}`).join(", "),
  );
  const known = users.data?.users ?? [];
  const knownIds = new Set(known.map((u) => u.id));
  const unknown = checked.filter((id) => !knownIds.has(id));
  const value: PinNotifySettings = {
    users: checked,
    services: splitList(services),
  };
  const toggle = (id: string, on: boolean) => {
    setChecked(on ? [...checked, id] : checked.filter((c) => c !== id));
  };
  return (
    <FormSection
      legend={SECTION.pinNotify.title}
      help={SECTION.pinNotify.intro}
      paths={["pin_notify"]}
    >
      <Field path="pin_notify.users" {...fieldProps(text("pin_notify.users"))}>
        <ul
          className="attached"
          aria-label="HA users for pin notices"
          data-path="pin_notify.users"
        >
          {known.map((user) => (
            <li key={user.id}>
              <label className="checkbox">
                <input
                  type="checkbox"
                  aria-describedby={helpId("pin_notify.users")}
                  checked={checked.includes(user.id)}
                  onChange={(e) => {
                    toggle(user.id, e.target.checked);
                  }}
                />
                {userLabel(user)}
              </label>
            </li>
          ))}
          {unknown.map((id) => (
            <li key={id}>
              <label className="checkbox">
                <input
                  type="checkbox"
                  aria-describedby={helpId("pin_notify.users")}
                  checked
                  onChange={() => {
                    toggle(id, false);
                  }}
                />
                <code>{id}</code>
              </label>
            </li>
          ))}
        </ul>
      </Field>
      <Field
        path="pin_notify.services"
        {...fieldProps(text("pin_notify.services"))}
      >
        <input
          id="pin_notify.services"
          data-path="pin_notify.services"
          aria-describedby={helpId("pin_notify.services")}
          placeholder={NOTES.notifyPlaceholder}
          value={services}
          onChange={(e) => {
            setServices(e.target.value);
          }}
        />
      </Field>
      <SettingsError error={patch.error} />
      <button
        type="button"
        className="primary"
        disabled={patch.isPending}
        aria-busy={patch.isPending}
        onClick={() => {
          patch.mutate({ pin_notify: value });
        }}
      >
        Save pin notices
      </button>
    </FormSection>
  );
}

// ----------------------------------------------------------------- prices

interface PriceRow {
  key: string;
  input: string;
  output: string;
  cache_read: string;
  cache_write: string;
  /** "12h=5, 30m=2.5": cache-write rates for single lifetimes. */
  cache_write_lifetimes: string;
}

function lifetimeRatesText(
  rates: Partial<Record<CacheLifetime, number>> | null | undefined,
): string {
  return Object.entries(rates ?? {})
    .map(([lifetime, rate]) => `${lifetime}=${String(rate)}`)
    .join(", ");
}

function lifetimeRates(text: string): Partial<Record<CacheLifetime, number>> {
  const result: Partial<Record<CacheLifetime, number>> = {};
  for (const part of text.split(",")) {
    const [lifetime, rate] = part.split("=").map((s) => s.trim());
    if (lifetime && rate) result[lifetime as CacheLifetime] = Number(rate);
  }
  return result;
}

function toRows(overrides: Record<string, PriceOverride> | null): PriceRow[] {
  return Object.entries(overrides ?? {}).map(([key, p]) => ({
    key,
    input: String(p.input),
    output: p.output === undefined ? "" : String(p.output),
    cache_read: p.cache_read == null ? "" : String(p.cache_read),
    cache_write: p.cache_write == null ? "" : String(p.cache_write),
    cache_write_lifetimes: lifetimeRatesText(p.cache_write_lifetimes),
  }));
}

function fromRows(rows: PriceRow[]): Record<string, PriceOverride> {
  const result: Record<string, PriceOverride> = {};
  for (const row of rows) {
    if (!row.key.trim()) continue;
    const price: PriceOverride = { input: Number(row.input || "0") };
    if (row.output) price.output = Number(row.output);
    if (row.cache_read) price.cache_read = Number(row.cache_read);
    if (row.cache_write) price.cache_write = Number(row.cache_write);
    const lifetimes = lifetimeRates(row.cache_write_lifetimes);
    if (Object.keys(lifetimes).length > 0)
      price.cache_write_lifetimes = lifetimes;
    result[row.key.trim()] = price;
  }
  return result;
}

const RATE_FIELDS = ["input", "output", "cache_read", "cache_write"] as const;

function Prices({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const [rows, setRows] = useState<PriceRow[]>(
    toRows(data.settings.price_overrides),
  );
  const autoUpdate =
    data.settings.genai_prices_auto_update ??
    data.defaults.genai_prices_auto_update ??
    false;
  const update = (index: number, change: Partial<PriceRow>) => {
    setRows(rows.map((r, i) => (i === index ? { ...r, ...change } : r)));
  };
  return (
    <FormSection
      legend={SECTION.prices.title}
      help={SECTION.prices.intro}
      paths={["price_overrides", "genai_prices_auto_update"]}
    >
      <Field path="price_overrides" {...fieldProps(text("price_overrides"))}>
        <TableWrap>
          <table className="data" data-path="price_overrides">
            <thead>
              <tr>
                <th>Key</th>
                <th>Input</th>
                <th>Output</th>
                <th>Cache read</th>
                <th>Cache write</th>
                <th>Cache write by lifetime</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr>
                  <td colSpan={7} className="muted">
                    No overrides.
                  </td>
                </tr>
              ) : null}
              {rows.map((row, index) => (
                <tr key={index}>
                  <td>
                    <input
                      aria-label={`Price key ${index + 1}`}
                      aria-describedby={helpId("price_overrides")}
                      value={row.key}
                      onChange={(e) => {
                        update(index, { key: e.target.value });
                      }}
                    />
                  </td>
                  {RATE_FIELDS.map((field) => (
                    <td key={field}>
                      <input
                        type="number"
                        min={0}
                        step="any"
                        aria-label={`${field} ${index + 1}`}
                        aria-describedby={helpId("price_overrides")}
                        value={row[field]}
                        onChange={(e) => {
                          update(index, { [field]: e.target.value });
                        }}
                      />
                    </td>
                  ))}
                  <td>
                    <input
                      aria-label={`cache_write_lifetimes ${index + 1}`}
                      aria-describedby={helpId("price_overrides")}
                      placeholder="12h=5"
                      value={row.cache_write_lifetimes}
                      onChange={(e) => {
                        update(index, {
                          cache_write_lifetimes: e.target.value,
                        });
                      }}
                    />
                  </td>
                  <td>
                    <button
                      type="button"
                      onClick={() => {
                        setRows(rows.filter((_, i) => i !== index));
                      }}
                    >
                      Remove
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      </Field>
      <button
        type="button"
        onClick={() => {
          setRows([
            ...rows,
            {
              key: "",
              input: "",
              output: "",
              cache_read: "",
              cache_write: "",
              cache_write_lifetimes: "",
            },
          ]);
        }}
      >
        Add override
      </button>{" "}
      <button
        type="button"
        className="primary"
        disabled={patch.isPending}
        aria-busy={patch.isPending}
        onClick={() => {
          const overrides = fromRows(rows);
          patch.mutate({
            price_overrides:
              Object.keys(overrides).length > 0 ? overrides : null,
          });
        }}
      >
        Save prices
      </button>
      <Checkbox
        path="genai_prices_auto_update"
        label={text("genai_prices_auto_update").label}
        help={helpContent(text("genai_prices_auto_update"))}
        value={autoUpdate}
        disabled={patch.isPending}
        onChange={(checked) => {
          patch.mutate({ genai_prices_auto_update: checked });
        }}
      />
      <SettingsError error={patch.error} />
    </FormSection>
  );
}

// ------------------------------------------------------------ model labels

const TIERS: readonly ModelTier[] = ["light", "standard", "heavy"];
const MAX_NOTE = 200;

/** One row of the model label table (TASK-223). */
interface LabelRow {
  key: string;
  tier: ModelTier | "";
  note: string;
}

function labelRow(key: string, label: ModelLabel): LabelRow {
  return { key, tier: label.tier ?? "", note: label.note ?? "" };
}

/** The stored value of the rows: null when no row has a key. */
function labelsValue(rows: LabelRow[]): Record<string, ModelLabel> | null {
  const out: Record<string, ModelLabel> = {};
  for (const row of rows) {
    const key = row.key.trim();
    if (!key) continue;
    out[key] = { tier: row.tier || null, note: row.note.trim() || null };
  }
  return Object.keys(out).length ? out : null;
}

/** The operator tier and note of each model (TASK-223). The suggestions
 * (the job model defaults) are not stored: a button adds one as a row. */
function ModelLabels({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const [rows, setRows] = useState<LabelRow[]>(
    Object.entries(data.settings.model_labels ?? {}).map(([key, label]) =>
      labelRow(key, label),
    ),
  );
  if (!has(data, "model_labels")) return null;
  const update = (index: number, change: Partial<LabelRow>) => {
    setRows(rows.map((r, i) => (i === index ? { ...r, ...change } : r)));
  };
  const suggested = Object.entries(data.model_label_suggestions).filter(
    ([key]) => !rows.some((r) => r.key.trim() === key),
  );
  // A label needs a tier or a note.
  const incomplete = rows.some(
    (r) => r.key.trim() && !r.tier && !r.note.trim(),
  );
  // Each model has one label: a second row with the same key blocks Save.
  const keys = rows.map((r) => r.key.trim()).filter(Boolean);
  const duplicate = keys.find((key, i) => keys.indexOf(key) !== i);
  const describedBy = helpId("model_labels");
  return (
    <FormSection
      legend={SECTION.modelLabels.title}
      help={SECTION.modelLabels.intro}
      paths={["model_labels"]}
    >
      <Field path="model_labels" {...fieldProps(text("model_labels"))}>
        <TableWrap>
          <table className="data" data-path="model_labels">
            <thead>
              <tr>
                <th>Model</th>
                <th>Tier</th>
                <th>Note</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr>
                  <td colSpan={4} className="muted">
                    No labels.
                  </td>
                </tr>
              ) : null}
              {rows.map((row, index) => (
                <tr key={index}>
                  <td>
                    <input
                      aria-label={`Model key ${String(index + 1)}`}
                      aria-describedby={describedBy}
                      placeholder="openai:gpt-6-luna"
                      value={row.key}
                      onChange={(e) => {
                        update(index, { key: e.target.value });
                      }}
                    />
                  </td>
                  <td>
                    <select
                      aria-label={`Tier ${String(index + 1)}`}
                      aria-describedby={describedBy}
                      value={row.tier}
                      onChange={(e) => {
                        update(index, {
                          tier: e.target.value as LabelRow["tier"],
                        });
                      }}
                    >
                      <option value="">No tier</option>
                      {TIERS.map((tier) => (
                        <option key={tier} value={tier}>
                          {tier}
                        </option>
                      ))}
                    </select>
                  </td>
                  <td>
                    <input
                      aria-label={`Note ${String(index + 1)}`}
                      aria-describedby={describedBy}
                      maxLength={MAX_NOTE}
                      value={row.note}
                      onChange={(e) => {
                        update(index, { note: e.target.value });
                      }}
                    />
                  </td>
                  <td>
                    <button
                      type="button"
                      onClick={() => {
                        setRows(rows.filter((_, i) => i !== index));
                      }}
                    >
                      Remove
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      </Field>
      {suggested.length ? (
        <div className="actions" role="group" aria-label="Suggested labels">
          {suggested.map(([key, label]) => (
            <button
              key={key}
              type="button"
              onClick={() => {
                setRows([...rows, labelRow(key, label)]);
              }}
            >
              Add suggestion: {key}
              {label.tier ? ` (${label.tier})` : ""}
            </button>
          ))}
        </div>
      ) : null}
      {duplicate ? (
        <p className="error-box" role="alert">
          Two rows have the model {duplicate}. Remove one.
        </p>
      ) : null}
      <button
        type="button"
        onClick={() => {
          setRows([...rows, { key: "", tier: "", note: "" }]);
        }}
      >
        Add label
      </button>{" "}
      <button
        type="button"
        className="primary"
        disabled={patch.isPending || incomplete || duplicate !== undefined}
        aria-busy={patch.isPending}
        onClick={() => {
          patch.mutate({ model_labels: labelsValue(rows) });
        }}
      >
        Save labels
      </button>
      <SettingsError error={patch.error} />
    </FormSection>
  );
}

// ------------------------------------------------------------ code agents

/** The settings of this section, in display order. */
const AGENT_FIELDS: readonly SettingName[] = [
  "allowed_models",
  "refusal_fallback_model",
  "library_skills_default",
  "repo_git_warning_mb",
  "commit_reminder_hours",
];

/** The models that the agents of a harness may use, and the defaults of
 * their agents. Each field shows only when the harness has the setting. */
function AgentModels({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const [gitWarning, setGitWarning] = useState(
    numberText(data.settings.repo_git_warning_mb),
  );
  const [reminder, setReminder] = useState(
    numberText(data.settings.commit_reminder_hours ?? null),
  );
  const fallback =
    data.settings.refusal_fallback_model ??
    data.defaults.refusal_fallback_model ??
    "off";
  const fallbackDefault = data.defaults.refusal_fallback_model ?? null;
  const [allowed, setAllowed] = useState(
    (data.settings.allowed_models ?? []).join("\n"),
  );
  /** The stored value of the allowed models: null for the default. */
  function allowedValue(): string[] | null {
    const lines = allowed
      .split("\n")
      .map((l) => l.trim())
      .filter(Boolean);
    return lines.length ? lines : null;
  }
  const library = useQuery({
    ...librarySkillsQuery(),
    enabled: has(data, "library_skills_default"),
  });
  const skillsDefault = data.defaults.library_skills_default ?? [];
  const [skills, setSkills] = useState<string[]>(
    data.settings.library_skills_default ?? skillsDefault,
  );
  /** The stored value of the default library skills: null for the
   * built-in default set. */
  function skillsValue(): string[] | null {
    const same =
      skills.length === skillsDefault.length &&
      skills.every((n) => skillsDefault.includes(n));
    return same ? null : skills;
  }
  const [fallbackOn, setFallbackOn] = useState(fallback !== "off");
  const [fallbackProvider, setFallbackProvider] = useState<Provider>(
    fallback === "off" ? "openrouter" : fallback.provider,
  );
  const [fallbackModel, setFallbackModel] = useState(
    fallback === "off" ? "" : fallback.model,
  );
  /** The stored value of the refusal fallback model: null for the default. */
  function fallbackValue(): DecisionModelRef | "off" | null {
    if (!fallbackOn) return "off";
    const chosen = { provider: fallbackProvider, model: fallbackModel.trim() };
    if (
      fallbackDefault &&
      fallbackDefault !== "off" &&
      fallbackDefault.provider === chosen.provider &&
      fallbackDefault.model === chosen.model
    )
      return null;
    return chosen;
  }
  if (!hasAny(data, AGENT_FIELDS)) return null;
  return (
    <FormSection
      legend={SECTION.agents.title}
      help={SECTION.agents.intro}
      paths={AGENT_FIELDS.filter((n) => has(data, n))}
    >
      {has(data, "allowed_models") ? (
        <Field path="allowed_models" {...fieldProps(text("allowed_models"))}>
          <textarea
            id="allowed_models"
            aria-describedby={helpId("allowed_models")}
            rows={4}
            placeholder={(data.defaults.allowed_models ?? []).join("\n")}
            value={allowed}
            onChange={(e) => {
              setAllowed(e.target.value);
            }}
          />
        </Field>
      ) : null}
      {has(data, "repo_git_warning_mb") ? (
        <Field
          path="repo_git_warning_mb"
          {...fieldProps(text("repo_git_warning_mb"))}
        >
          <input
            id="repo_git_warning_mb"
            aria-describedby={helpId("repo_git_warning_mb")}
            type="number"
            min={1}
            max={1000000}
            step="1"
            placeholder={String(data.defaults.repo_git_warning_mb ?? "")}
            value={gitWarning}
            onChange={(e) => {
              setGitWarning(e.target.value);
            }}
          />
        </Field>
      ) : null}
      {has(data, "commit_reminder_hours") ? (
        <Field
          path="commit_reminder_hours"
          {...fieldProps(text("commit_reminder_hours"))}
        >
          <input
            id="commit_reminder_hours"
            aria-describedby={helpId("commit_reminder_hours")}
            type="number"
            min={1}
            max={168}
            step="1"
            placeholder={String(data.defaults.commit_reminder_hours ?? "")}
            value={reminder}
            onChange={(e) => {
              setReminder(e.target.value);
            }}
          />
        </Field>
      ) : null}
      {has(data, "refusal_fallback_model") ? (
        <Field
          path="refusal_fallback_model"
          {...fieldProps(text("refusal_fallback_model"))}
        >
          <label className="row">
            <input
              type="checkbox"
              aria-describedby={helpId("refusal_fallback_model")}
              checked={fallbackOn}
              onChange={(e) => {
                setFallbackOn(e.target.checked);
              }}
            />
            Use a refusal fallback model
          </label>
          <div className="row" data-path="refusal_fallback_model">
            <select
              aria-label="Refusal fallback provider"
              aria-describedby={helpId("refusal_fallback_model")}
              disabled={!fallbackOn}
              value={fallbackProvider}
              onChange={(e) => {
                setFallbackProvider(e.target.value as Provider);
              }}
            >
              {DECISION_PROVIDERS.map((p) => (
                <option key={p} value={p}>
                  {PROVIDER_NAMES[p]}
                </option>
              ))}
            </select>
            <input
              aria-label="Refusal fallback model"
              aria-describedby={helpId("refusal_fallback_model")}
              list="refusal-fallback-models"
              disabled={!fallbackOn}
              value={fallbackModel}
              onChange={(e) => {
                setFallbackModel(e.target.value);
              }}
            />
            <ModelSuggestions
              id="refusal-fallback-models"
              provider={fallbackProvider}
            />
          </div>
        </Field>
      ) : null}
      {has(data, "library_skills_default") ? (
        <Field
          path="library_skills_default"
          {...fieldProps(text("library_skills_default"))}
        >
          {library.data ? (
            <ul className="checkbox-list" data-path="library_skills_default">
              {library.data.map((skill) => (
                <li key={skill.name}>
                  <label className="row">
                    <input
                      type="checkbox"
                      aria-describedby={helpId("library_skills_default")}
                      checked={skills.includes(skill.name)}
                      onChange={(e) => {
                        setSkills(
                          e.target.checked
                            ? [...skills, skill.name]
                            : skills.filter((n) => n !== skill.name),
                        );
                      }}
                    />
                    <code>{skill.name}</code>
                  </label>
                </li>
              ))}
            </ul>
          ) : (
            <ErrorMessage error={library.error} />
          )}
        </Field>
      ) : null}
      <button
        type="button"
        className="primary"
        disabled={
          patch.isPending ||
          (has(data, "refusal_fallback_model") &&
            fallbackOn &&
            !fallbackModel.trim())
        }
        onClick={() => {
          patch.mutate({
            repo_git_warning_mb: gitWarning.trim() ? Number(gitWarning) : null,
            commit_reminder_hours: reminder.trim() ? Number(reminder) : null,
            refusal_fallback_model: fallbackValue(),
            allowed_models: allowedValue(),
            library_skills_default: skillsValue(),
          });
        }}
      >
        Save
      </button>
      <SettingsError error={patch.error} />
    </FormSection>
  );
}

// -------------------------------------------------------- job models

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

function jobModelText(ref: ModelRef): string {
  const effort = ref.reasoning_effort ? `, effort ${ref.reasoning_effort}` : "";
  return `${ref.provider}:${ref.model}${effort}`;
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
function JobModels({ data }: { data: ScopedSettings }) {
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

// -------------------------------------------------------- decision models

function DecisionModels({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const [rows, setRows] = useState<ModelRef[]>(
    data.settings.decision_models ?? data.defaults.decision_models ?? [],
  );
  return !has(data, "decision_models") ? null : (
    <FormSection
      legend={SECTION.decisionModels.title}
      help={SECTION.decisionModels.intro}
      paths={["decision_models"]}
    >
      <ul>
        {data.built_in_decision_models.map((m) => (
          <li key={`${m.provider}:${m.model}`}>
            <code>
              {m.provider} · {m.model}
            </code>{" "}
            <span className="muted">built in</span>
          </li>
        ))}
      </ul>
      <Field path="decision_models" {...fieldProps(text("decision_models"))}>
        {rows.map((row, index) => (
          <div className="row" key={index} data-path="decision_models">
            <select
              aria-label={`Decision provider ${index + 1}`}
              aria-describedby={helpId("decision_models")}
              value={row.provider}
              onChange={(e) => {
                setRows(
                  rows.map((r, i) =>
                    i === index
                      ? { ...r, provider: e.target.value as Provider }
                      : r,
                  ),
                );
              }}
            >
              {DECISION_PROVIDERS.map((p) => (
                <option key={p} value={p}>
                  {PROVIDER_NAMES[p]}
                </option>
              ))}
            </select>
            <input
              aria-label={`Decision model ${index + 1}`}
              aria-describedby={helpId("decision_models")}
              value={row.model}
              onChange={(e) => {
                setRows(
                  rows.map((r, i) =>
                    i === index ? { ...r, model: e.target.value } : r,
                  ),
                );
              }}
            />
            <button
              type="button"
              onClick={() => {
                setRows(rows.filter((_, i) => i !== index));
              }}
            >
              Remove
            </button>
          </div>
        ))}
      </Field>
      <button
        type="button"
        onClick={() => {
          setRows([...rows, { provider: "openrouter", model: "" }]);
        }}
      >
        Add model
      </button>{" "}
      <button
        type="button"
        className="primary"
        disabled={patch.isPending}
        aria-busy={patch.isPending}
        onClick={() => {
          const models = rows
            .map((r) => ({ ...r, model: r.model.trim() }))
            .filter((r) => r.model);
          patch.mutate({ decision_models: models.length ? models : null });
        }}
      >
        Save decision models
      </button>
      <SettingsError error={patch.error} />
    </FormSection>
  );
}

// -------------------------------------------------------------- reset all

/**
 * "Reset all settings". The API keys stay unless the person selects the
 * key option. The embedding model has its own option, because a change of
 * it changes the search of all agents.
 */
function ResetAllDialog({
  data,
  onClose,
}: {
  data: SettingsResponse;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const [apiKeys, setApiKeys] = useState(false);
  const [embeddingOff, setEmbeddingOff] = useState(false);
  const embedding = useQuery(knowledgeSettingsQuery());
  const preview = useQuery({
    queryKey: ["settings-reset-preview", apiKeys],
    queryFn: () => api.previewSettingsReset({ api_keys: apiKeys }),
    staleTime: 0,
  });
  const storedKeys = PROVIDERS.filter(
    (p) => data.keys[p].source === "settings",
  );
  const hasEmbedding = Boolean(embedding.data?.embedding);
  const reset = useMutation({
    mutationFn: async () => {
      const result = await api.resetSettings({ api_keys: apiKeys });
      if (embeddingOff && hasEmbedding) await api.setEmbedding(null);
      return result;
    },
    onSuccess: async (result) => {
      await settingsSaved(client, result);
      await client.invalidateQueries({ queryKey: keys.knowledge });
      onClose();
    },
  });
  const changes = (preview.data?.changes ?? []).map((c) => ({
    path: c.name,
    old: c.old,
    new: c.default,
  }));
  const deletedKeys = preview.data?.api_keys ?? [];
  const nothing =
    preview.data !== undefined &&
    changes.length === 0 &&
    deletedKeys.length === 0 &&
    !(embeddingOff && hasEmbedding);
  return (
    <Dialog
      label="Reset all settings"
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="primary"
            disabled={!preview.data || nothing || reset.isPending}
            aria-busy={reset.isPending}
            onClick={() => {
              reset.mutate();
            }}
          >
            Reset all
          </button>
        </>
      }
    >
      <p>
        Every setting returns to its default. The API keys stay unless you
        select the option below.
      </p>
      {storedKeys.length > 0 ? (
        <label className="checkbox">
          <input
            type="checkbox"
            checked={apiKeys}
            onChange={(e) => {
              setApiKeys(e.target.checked);
            }}
          />
          Also delete the API keys set here
        </label>
      ) : null}
      {hasEmbedding ? (
        <label className="checkbox">
          <input
            type="checkbox"
            checked={embeddingOff}
            onChange={(e) => {
              setEmbeddingOff(e.target.checked);
            }}
          />
          Also turn off the embedding model (search then uses keywords only)
        </label>
      ) : null}
      <ErrorMessage error={preview.error ?? reset.error} />
      {preview.isPending ? (
        <Loading />
      ) : (
        <ChangeList
          changes={changes}
          show={(path, value) =>
            formatSetting(baseName(path), value) ?? formatValue(value)
          }
        />
      )}
      {deletedKeys.length > 0 ? (
        <p role="note">
          These API keys are deleted:{" "}
          {deletedKeys.map((p) => PROVIDER_NAMES[p]).join(", ")}. A restore does
          not bring a key back.
        </p>
      ) : null}
      {embeddingOff && hasEmbedding ? (
        <p role="note">
          The embedding model is turned off. Undo in the settings history does
          not turn it on again: choose the model again.
        </p>
      ) : null}
      <p className="help">{UNDO_NOTE}</p>
    </Dialog>
  );
}

// ---------------------------------------------------------------- history

const ACTION_TEXT: Record<SettingsHistoryEntry["action"], string> = {
  change: "Change",
  reset: "Reset",
  restore: "Restore",
  key_set: "API key set",
  key_delete: "API key deleted",
};

function actorText(entry: SettingsHistoryEntry): string {
  if (entry.actor.kind === "agent") return `agent ${entry.actor.id ?? ""}`;
  if (entry.actor.kind === "app") return "the app";
  return "a person";
}

/**
 * The settings history. "Undo" returns the settings to the state before a
 * change. It never changes an API key.
 */
function SettingsHistory({ data }: { data: SettingsResponse }) {
  const history = useQuery(settingsHistoryQuery());
  const [undo, setUndo] = useState<SettingsHistoryEntry | null>(null);
  const entries = history.data ?? [];
  return (
    <Card
      title={
        <>
          {SECTION.history.title}{" "}
          <Toggletip name={SECTION.history.title}>
            {SECTION.history.intro}
          </Toggletip>
        </>
      }
    >
      <ErrorMessage error={history.error} />
      {history.isPending ? (
        <Loading />
      ) : entries.length === 0 ? (
        <EmptyState>No changes yet.</EmptyState>
      ) : (
        <TableWrap>
          <table className="data">
            <thead>
              <tr>
                <th>Time</th>
                <th>Change</th>
                <th>Settings</th>
                <th>By</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {entries.map((entry) => {
                const keyOnly = entry.names.every((n) =>
                  n.startsWith("api_key."),
                );
                return (
                  <tr key={entry.id}>
                    <td>{formatDate(entry.changed_at)}</td>
                    <td>{ACTION_TEXT[entry.action]}</td>
                    <td>
                      {entry.names.map((n) => (
                        <code key={n}>{n} </code>
                      ))}
                    </td>
                    <td>{actorText(entry)}</td>
                    <td>
                      {keyOnly ? null : (
                        <button
                          type="button"
                          aria-label={`Undo change ${entry.id}`}
                          onClick={() => {
                            setUndo(entry);
                          }}
                        >
                          Undo
                        </button>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </TableWrap>
      )}
      {undo ? (
        <UndoDialog
          data={data}
          entry={undo}
          onClose={() => {
            setUndo(null);
          }}
        />
      ) : null}
    </Card>
  );
}

function UndoDialog({
  data,
  entry,
  onClose,
}: {
  data: SettingsResponse;
  entry: SettingsHistoryEntry;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const restore = useMutation({
    mutationFn: () => api.restoreSettings(entry.id, "before"),
    onSuccess: async (result) => {
      await settingsSaved(client, result);
      onClose();
    },
  });
  // Each stored name of each tab (TASK-208.4). A stored name holds a dot,
  // so the change list compares whole values, not the parts of a value.
  const changes = data.scopes
    .flatMap((s) => s.settings)
    .filter((name) => !sameValue(data.settings[name], entry.before[name]))
    .map((name) => ({
      path: name,
      old: data.settings[name],
      new: entry.before[name],
    }))
    .map((c) => ({
      ...c,
      // A stored null means the default.
      old: c.old ?? "default",
      new: c.new ?? "default",
    }));
  return (
    <Dialog
      label={`Undo change ${entry.id}`}
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="primary"
            disabled={restore.isPending || changes.length === 0}
            aria-busy={restore.isPending}
            onClick={() => {
              restore.mutate();
            }}
          >
            Undo
          </button>
        </>
      }
    >
      <p>
        The settings return to the state before this change. The restore is a
        new settings change. API keys do not change.
      </p>
      <ChangeList
        changes={changes}
        show={(path, value) =>
          value === "default"
            ? "default"
            : (formatSetting(baseName(path), value) ?? formatValue(value))
        }
      />
      <ErrorMessage error={restore.error} />
    </Dialog>
  );
}

// ---------------------------------------------------------------- prompts

const PROMPT_FIELDS: readonly PromptName[] = [
  "review_prompt",
  "summary_instructions",
];

/** The wake-up note (of conversation triggers without instructions) and
 * the summary instructions of all agents (task-26). */
function PromptSettings({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const [values, setValues] = useState<Record<PromptName, string | null>>({
    review_prompt: data.settings.review_prompt,
    summary_instructions: data.settings.summary_instructions,
  });
  return !hasAny(data, PROMPT_FIELDS) ? null : (
    <FormSection
      legend={SECTION.prompts.title}
      help={SECTION.prompts.intro}
      paths={PROMPT_FIELDS.filter((n) => has(data, n))}
    >
      {PROMPT_FIELDS.filter((n) => has(data, n)).map((name) => (
        <Field key={name} path={name} {...fieldProps(text(name))}>
          <PromptField
            path={name}
            value={values[name]}
            inherited={{ text: data.defaults[name] ?? "", level: "default" }}
            onChange={(value) => {
              setValues((current) => ({ ...current, [name]: value }));
            }}
          />
        </Field>
      ))}
      <SettingsError error={patch.error} />
      <button
        type="button"
        className="primary"
        disabled={patch.isPending}
        aria-busy={patch.isPending}
        onClick={() => {
          patch.mutate(values);
        }}
      >
        Save prompts
      </button>
    </FormSection>
  );
}

// ------------------------------------------------------------ prompt cache

const OVERRIDE_EXAMPLE = `{
  "openai:<model>": {
    "form": "openai_ttl",
    "lifetimes": { "30m": 1.25, "12h": 2.5 },
    "default": "30m"
  }
}`;

function PromptCache({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const table = useQuery(cacheLifetimesQuery());
  const stored = data.settings.cache_lifetime_overrides;
  const [overridesText, setOverridesText] = useState(
    stored ? JSON.stringify(stored, null, 2) : "",
  );
  const [parseError, setParseError] = useState<string | null>(null);
  const [tableOpen, setTableOpen] = useState(false);
  const lifetimes = table.data?.lifetimes ?? [];
  const value = data.settings.default_cache_lifetime ?? "";
  const firstParty =
    data.settings.openrouter_anthropic_first_party ??
    data.defaults.openrouter_anthropic_first_party ??
    true;
  const paths = inScope(data, [
    "default_cache_lifetime",
    "cache_lifetime_overrides",
    "openrouter_anthropic_first_party",
  ]);
  if (!paths.length) return null;
  const overridesHere = has(data, "cache_lifetime_overrides");
  return (
    <FormSection
      legend={SECTION.cache.title}
      help={SECTION.cache.intro}
      paths={paths}
    >
      {has(data, "default_cache_lifetime") ? (
        <Field
          path="default_cache_lifetime"
          {...fieldProps(text("default_cache_lifetime"))}
        >
          <select
            id="default_cache_lifetime"
            aria-describedby={helpId("default_cache_lifetime")}
            value={value}
            disabled={patch.isPending}
            aria-busy={patch.isPending}
            onChange={(e) => {
              patch.mutate({
                default_cache_lifetime: e.target.value
                  ? (e.target.value as CacheLifetime)
                  : null,
              });
            }}
          >
            <option value="">Provider default</option>
            {lifetimes.map((l) => (
              <option key={l.id} value={l.id}>
                {l.label}
              </option>
            ))}
          </select>
        </Field>
      ) : null}
      {overridesHere ? (
        <>
          <Field
            path="cache_lifetime_overrides"
            {...fieldProps(text("cache_lifetime_overrides"))}
          >
            <textarea
              id="cache_lifetime_overrides"
              aria-describedby={helpId("cache_lifetime_overrides")}
              rows={6}
              placeholder={OVERRIDE_EXAMPLE}
              value={overridesText}
              onChange={(e) => {
                setOverridesText(e.target.value);
              }}
            />
          </Field>
          <button
            type="button"
            className="primary"
            disabled={patch.isPending}
            aria-busy={patch.isPending}
            onClick={() => {
              let overrides: Record<string, CacheLifetimeEntry> | null = null;
              if (overridesText.trim()) {
                try {
                  overrides = JSON.parse(overridesText) as Record<
                    string,
                    CacheLifetimeEntry
                  >;
                } catch {
                  setParseError("The overrides are not valid JSON.");
                  return;
                }
              }
              setParseError(null);
              patch.mutate({ cache_lifetime_overrides: overrides });
            }}
          >
            Save overrides
          </button>
          {parseError ? (
            <div className="error-box" role="alert">
              {parseError}
            </div>
          ) : null}
        </>
      ) : null}
      {has(data, "openrouter_anthropic_first_party") ? (
        <Checkbox
          path="openrouter_anthropic_first_party"
          label={text("openrouter_anthropic_first_party").label}
          help={helpContent(text("openrouter_anthropic_first_party"))}
          value={firstParty}
          disabled={patch.isPending}
          onChange={(checked) => {
            patch.mutate({ openrouter_anthropic_first_party: checked });
          }}
        />
      ) : null}
      <SettingsError error={patch.error} />
      {table.data && overridesHere ? (
        <details
          onToggle={(e) => {
            setTableOpen(e.currentTarget.open);
          }}
        >
          <summary>
            Lifetime table ({Object.keys(table.data.models).length} models)
          </summary>
          {tableOpen ? (
            <TableWrap>
              <table className="data">
                <thead>
                  <tr>
                    <th>Model</th>
                    <th>Lifetimes</th>
                    <th>Provider default</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(table.data.models).map(([key, entry]) => (
                    <tr key={key}>
                      <td>
                        <code>{key}</code>
                      </td>
                      <td>
                        {entry.lifetimes.length
                          ? entry.lifetimes.map((l) => l.effect).join("; ")
                          : "none"}
                      </td>
                      <td>
                        {entry.default
                          ? `${entry.default}${entry.default_needs_markers ? " (at cache markers)" : ""}`
                          : "not known"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </TableWrap>
          ) : null}
        </details>
      ) : null}
    </FormSection>
  );
}
