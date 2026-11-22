import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { ApiError, api } from "../api/client";
import {
  cacheLifetimesQuery,
  haUsersQuery,
  keys,
  knowledgeSettingsQuery,
  knowledgeStatusQuery,
  settingsHistoryQuery,
  settingsQuery,
} from "../api/queries";
import {
  PROVIDERS,
  type ApprovalSettings,
  type CacheLifetime,
  type CacheLifetimeEntry,
  type EmbeddingModel,
  type HaUser,
  type ModelRef,
  type PriceOverride,
  type PromptName,
  type Provider,
  type SettingName,
  type SettingValues,
  type SettingsHistoryEntry,
  type SettingsResponse,
} from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import {
  ChangeList,
  DefaultsProvider,
  FormSection,
} from "../components/defaults";
import {
  changesUnder,
  formatValue,
  sameValue,
} from "../components/defaultsContext";
import { Checkbox, Field, PromptField } from "../components/fields";
import {
  Card,
  Dialog,
  EmptyState,
  Loading,
  PageHeader,
  TableWrap,
} from "../components/ui";

const PROVIDER_NAMES: Record<Provider, string> = {
  openai: "OpenAI",
  openrouter: "OpenRouter",
};

/** The settings area (design section 7.2). */
export function Settings() {
  const settings = useQuery(settingsQuery());
  const [resetAll, setResetAll] = useState(false);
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
      <ErrorMessage error={settings.error} />
      {settings.data && resetAll ? (
        <ResetAllDialog
          data={settings.data}
          onClose={() => {
            setResetAll(false);
          }}
        />
      ) : null}
      {settings.data ? (
        <SettingsDefaults data={settings.data}>
          <ApiKeys data={settings.data} />
          <Embedding />
          <Budgets key={budgetKey(settings.data)} data={settings.data} />
          <Approvals
            key={JSON.stringify(settings.data.settings.approvals)}
            data={settings.data}
          />
          <Prices
            key={JSON.stringify([
              settings.data.settings.price_overrides,
              settings.data.settings.genai_prices_auto_update,
            ])}
            data={settings.data}
          />
          <DecisionModels
            key={JSON.stringify(settings.data.settings.decision_models)}
            data={settings.data}
          />
          <PromptSettings
            key={JSON.stringify([
              settings.data.settings.review_prompt,
              settings.data.settings.summary_instructions,
            ])}
            data={settings.data}
          />
          <PromptCache
            key={JSON.stringify([
              settings.data.settings.default_cache_lifetime,
              settings.data.settings.cache_lifetime_overrides,
            ])}
            data={settings.data}
          />
          <SettingsHistory data={settings.data} />
        </SettingsDefaults>
      ) : settings.isPending ? (
        <Loading />
      ) : null}
    </section>
  );
}

function budgetKey(data: SettingsResponse): string {
  return `${data.settings.installation_daily_budget_usd}-${data.settings.agent_daily_budget_usd}`;
}

const SETTING_NAMES: readonly SettingName[] = [
  "installation_daily_budget_usd",
  "agent_daily_budget_usd",
  "price_overrides",
  "genai_prices_auto_update",
  "decision_models",
  "approvals",
  "review_prompt",
  "summary_instructions",
  "default_cache_lifetime",
  "cache_lifetime_overrides",
];

/**
 * Settings that inherit a built-in text when they are `null`. Such a
 * setting is modified when its stored value is not `null`.
 */
const INHERITED: readonly SettingName[] = [
  "review_prompt",
  "summary_instructions",
];

/** Each setting with its value in use: the stored value or the default. */
function effective(data: SettingsResponse): SettingValues {
  const out = { ...data.settings };
  for (const name of SETTING_NAMES) {
    if (out[name] === null && !INHERITED.includes(name)) {
      (out as Record<string, unknown>)[name] = data.defaults[name];
    }
  }
  return out;
}

function count(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** The defaults for the marks: an inherited text has the default `null`. */
function markDefaults(data: SettingsResponse): SettingValues {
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
  if (path === "approvals.approvers" && Array.isArray(value))
    return value.length ? count(value.length, "user", "users") : "none";
  if (path === "price_overrides" && value && typeof value === "object")
    return Object.keys(value).length
      ? count(Object.keys(value).length, "override", "overrides")
      : "no overrides";
  if (path === "default_cache_lifetime" && value === null)
    return "the provider default";
  if (path === "cache_lifetime_overrides" && value && typeof value === "object")
    return Object.keys(value).length
      ? count(Object.keys(value).length, "override", "overrides")
      : "the built-in table";
  if (path === "decision_models" && Array.isArray(value))
    return value.length
      ? (value as ModelRef[]).map((m) => `${m.provider}:${m.model}`).join(", ")
      : "built-in list only";
  if (
    path === "approvals.notify_services" &&
    value &&
    typeof value === "object"
  )
    return Object.keys(value).length
      ? count(Object.keys(value).length, "approver list", "approver lists")
      : "the phones of each approver";
  return undefined;
}

const UNDO_NOTE =
  "The reset is a settings change. Undo it with the Undo action in the settings history below.";

/**
 * The defaults context of the settings screen. A field reset sends `null`
 * for each setting that returns fully to its default, and the new value
 * for a setting that keeps other changed parts.
 */
function SettingsDefaults({
  data,
  children,
}: {
  data: SettingsResponse;
  children: ReactNode;
}) {
  const client = useQueryClient();
  const reset = useMutation({
    mutationFn: async (next: SettingValues) => {
      const names = SETTING_NAMES.filter(
        (n) => !sameValue(next[n], effective(data)[n]),
      );
      const marks = markDefaults(data);
      const whole = names.filter((n) => sameValue(next[n], marks[n]));
      if (whole.length === names.length) {
        return api.resetSettings({ settings: names });
      }
      return api.patchSettings(
        Object.fromEntries(
          names.map((n) => [n, whole.includes(n) ? null : next[n]]),
        ),
      );
    },
    onSuccess: async (result) => {
      client.setQueryData(keys.settings, result);
      await client.invalidateQueries({ queryKey: keys.settingsHistory });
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

/** Save a settings change and put the response in the query cache. */
function usePatch() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (changes: Partial<SettingValues>) => api.patchSettings(changes),
    onSuccess: async (data) => {
      client.setQueryData(keys.settings, data);
      await client.invalidateQueries({ queryKey: keys.settingsHistory });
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

function ApiKeys({ data }: { data: SettingsResponse }) {
  return (
    <fieldset>
      <legend>Providers and API keys</legend>
      <p className="help">
        The app shows a key only in masked form. It never sends keys to HA and
        never writes them to the log. A key set here wins over the app options
        and the environment.
      </p>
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
  data: SettingsResponse;
}) {
  const client = useQueryClient();
  const info = data.keys[provider];
  const [value, setValue] = useState("");
  const onSuccess = (result: SettingsResponse) => {
    client.setQueryData(keys.settings, result);
    setValue("");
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
        <label htmlFor={`key-${provider}`}>{label}</label>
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
      <small className="help">Default: {defaultText}.</small>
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
        note: "Search then uses keywords only. Choose the model again to undo it.",
        busy: save.isPending,
      }}
    >
      <FormSection legend="Embedding model" paths={["embedding"]}>
        <p className="help">
          The embedding model turns text into vectors for the search of all
          agents. Without a model, search uses keywords only.
        </p>
        <Field path="embedding" label="" name="Embedding model">
          <p>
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
            <label htmlFor="embedding-provider">Provider</label>
            <select
              id="embedding-provider"
              value={provider}
              onChange={(e) => {
                setProvider(e.target.value as Provider);
              }}
            >
              {PROVIDERS.map((p) => (
                <option key={p} value={p}>
                  {PROVIDER_NAMES[p]}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="embedding-model">Model</label>
            <input
              id="embedding-model"
              placeholder="text-embedding-3-small"
              value={model}
              onChange={(e) => {
                setModel(e.target.value);
              }}
            />
          </div>
          <div className="field">
            <label htmlFor="embedding-dimensions">Dimensions</label>
            <input
              id="embedding-dimensions"
              type="number"
              min={1}
              placeholder="Model default"
              value={dimensions}
              onChange={(e) => {
                setDimensions(e.target.value);
              }}
            />
          </div>
        </div>
        {changed ? (
          <div className="warning-box" role="note">
            <p>
              With this model, the app sends text to {PROVIDER_NAMES[provider]}:
              the text of documents and files in all stores, the agent history
              and the names of HA entities. The provider charges for it.
            </p>
            <p>
              A change of model starts a full re-index in the background. Search
              uses keywords for texts that wait for a new vector.
            </p>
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

function Budgets({ data }: { data: SettingsResponse }) {
  const patch = usePatch();
  const [installation, setInstallation] = useState(
    numberText(data.settings.installation_daily_budget_usd),
  );
  const [agent, setAgent] = useState(
    numberText(data.settings.agent_daily_budget_usd),
  );
  const toValue = (text: string) => (text.trim() ? Number(text) : null);
  return (
    <FormSection
      legend="Budgets"
      paths={["installation_daily_budget_usd", "agent_daily_budget_usd"]}
    >
      <p className="help">
        Daily cost limits in USD. They reset at local midnight. An empty field
        uses the app option value.
      </p>
      <div className="row">
        <Field
          path="installation_daily_budget_usd"
          label="Installation budget (USD per day)"
        >
          <input
            id="installation_daily_budget_usd"
            type="number"
            min={0}
            step="0.01"
            placeholder={String(data.defaults.installation_daily_budget_usd)}
            value={installation}
            onChange={(e) => {
              setInstallation(e.target.value);
            }}
          />
        </Field>
        <Field
          path="agent_daily_budget_usd"
          label="Default agent budget (USD per day)"
        >
          <input
            id="agent_daily_budget_usd"
            type="number"
            min={0}
            step="0.01"
            placeholder={String(data.defaults.agent_daily_budget_usd)}
            value={agent}
            onChange={(e) => {
              setAgent(e.target.value);
            }}
          />
        </Field>
      </div>
      <SettingsError error={patch.error} />
      <button
        type="button"
        className="primary"
        disabled={patch.isPending}
        aria-busy={patch.isPending}
        onClick={() => {
          patch.mutate({
            installation_daily_budget_usd: toValue(installation),
            agent_daily_budget_usd: toValue(agent),
          });
        }}
      >
        Save budgets
      </button>
    </FormSection>
  );
}

// -------------------------------------------------------------- approvals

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

function Approvals({ data }: { data: SettingsResponse }) {
  const patch = usePatch();
  const users = useQuery(haUsersQuery());
  const stored = data.settings.approvals;
  const [checked, setChecked] = useState<string[]>(stored?.approvers ?? []);
  const [others, setOthers] = useState("");
  const [timeout, setTimeoutText] = useState(
    String(stored?.timeout_seconds ?? 300),
  );
  const [services, setServices] = useState<Record<string, string>>(
    Object.fromEntries(
      Object.entries(stored?.notify_services ?? {}).map(([k, v]) => [
        k,
        v.map((s) => `notify.${s}`).join(", "),
      ]),
    ),
  );
  const known = users.data?.users ?? [];
  const knownIds = new Set(known.map((u) => u.id));
  const ids = [...new Set([...checked, ...splitList(others)])];
  const names = new Map(known.map((u) => [u.id, u.name]));
  const value: ApprovalSettings = {
    approvers: ids,
    timeout_seconds: Number(timeout),
    notify_services: Object.fromEntries(
      ids
        .map((id) => [id, splitList(services[id] ?? "")] as const)
        .filter(([, list]) => list.length > 0),
    ),
  };
  const toggle = (id: string, on: boolean) => {
    setChecked(on ? [...checked, id] : checked.filter((c) => c !== id));
    if (!on) {
      setOthers(
        splitList(others)
          .filter((c) => c !== id)
          .join("\n"),
      );
    }
  };
  // Approvers that the HA user list does not show (for example a user that
  // HA refused to list) stay visible as IDs.
  const unknown = checked.filter((id) => !knownIds.has(id));
  return (
    <FormSection legend="Approvers" paths={["approvals"]}>
      <p className="help">
        The HA users who can accept or reject tool calls that need approval.{" "}
        {stored === null
          ? "No approvers are set here: the app uses the approvals app option."
          : ""}
      </p>
      <Field path="approvals.approvers" label="" name="Approvers">
        {known.length > 0 ? (
          <ul className="attached" aria-label="HA users">
            {known.map((user) => (
              <li key={user.id}>
                <label className="checkbox">
                  <input
                    type="checkbox"
                    checked={ids.includes(user.id)}
                    onChange={(e) => {
                      toggle(user.id, e.target.checked);
                    }}
                  />
                  {userLabel(user)}
                </label>
              </li>
            ))}
          </ul>
        ) : (
          <p className="muted">
            The app cannot list the HA users
            {users.data?.reason ? ` (${users.data.reason})` : ""}. Enter the
            user IDs below.
          </p>
        )}
        {unknown.length > 0 ? (
          <p className="muted">
            Approvers not in the list:{" "}
            {unknown.map((id) => (
              <span key={id} className="chip">
                <code>{id}</code>
                <button
                  type="button"
                  aria-label={`Remove ${id}`}
                  onClick={() => {
                    toggle(id, false);
                  }}
                >
                  ×
                </button>
              </span>
            ))}
          </p>
        ) : null}
      </Field>
      <div className="field">
        <label htmlFor="approvers">Other user IDs</label>
        <textarea
          id="approvers"
          rows={2}
          value={others}
          onChange={(e) => {
            setOthers(e.target.value);
          }}
        />
        <span className="help">
          One HA user ID (32 hexadecimal characters) on each line. Find the ID
          in HA under Settings, People, Users.
        </span>
      </div>
      <Field path="approvals.notify_services" label="" name="Notify services">
        {ids.map((id) => (
          <div className="field" key={id}>
            <label htmlFor={`notify-${id}`}>
              Notify services for {names.get(id) ?? <code>{id}</code>}
            </label>
            <input
              id={`notify-${id}`}
              placeholder="Empty: the phones of the person of this user"
              value={services[id] ?? ""}
              onChange={(e) => {
                setServices({ ...services, [id]: e.target.value });
              }}
            />
            <span className="help">
              Optional. A list of notify.mobile_app_&lt;device&gt; services. It
              replaces the phones of the person of this user.
            </span>
          </div>
        ))}
      </Field>
      <Field
        path="approvals.timeout_seconds"
        label="Time limit (seconds)"
        help="An agent turn waits up to this time. Then the call counts as rejected."
      >
        <input
          id="approvals.timeout_seconds"
          type="number"
          min={1}
          max={3600}
          value={timeout}
          onChange={(e) => {
            setTimeoutText(e.target.value);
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
          patch.mutate({ approvals: value });
        }}
      >
        Save approvers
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

function Prices({ data }: { data: SettingsResponse }) {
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
      legend="Prices"
      paths={["price_overrides", "genai_prices_auto_update"]}
    >
      <p className="help">
        Prices in USD per million tokens. An override wins over the OpenRouter
        price list and the genai-prices library. The key is{" "}
        <code>&lt;price provider&gt;:&lt;model&gt;</code>, for example{" "}
        <code>openai:gpt-6</code> or <code>openrouter:vendor/model</code>.
        &quot;Cache write by lifetime&quot; sets the cache-write rate for single
        prompt cache lifetimes, for example <code>30m=2.5, 12h=5</code>. A
        lifetime without a rate costs the input rate times the multiplier of the
        lifetime table.
      </p>
      <Field path="price_overrides" label="" name="Price overrides">
        <TableWrap>
          <table className="data">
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
        label="Update the genai-prices data from GitHub once an hour"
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

// -------------------------------------------------------- decision models

function DecisionModels({ data }: { data: SettingsResponse }) {
  const patch = usePatch();
  const [rows, setRows] = useState<ModelRef[]>(
    data.settings.decision_models ?? data.defaults.decision_models ?? [],
  );
  return (
    <FormSection legend="Decision models" paths={["decision_models"]}>
      <p className="help">
        Agents and rules can use these decision models. The app has a built-in
        list. Add models that the providers offer and the list does not hold.
      </p>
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
      <Field path="decision_models" label="" name="Decision models">
        {rows.map((row, index) => (
          <div className="row" key={index}>
            <select
              aria-label={`Decision provider ${index + 1}`}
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
              {PROVIDERS.map((p) => (
                <option key={p} value={p}>
                  {PROVIDER_NAMES[p]}
                </option>
              ))}
            </select>
            <input
              aria-label={`Decision model ${index + 1}`}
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
      client.setQueryData(keys.settings, result);
      await client.invalidateQueries({ queryKey: keys.settingsHistory });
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
            formatSetting(path, value) ?? formatValue(value)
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
    <Card title="Settings history">
      <p className="help">
        Each change of the settings, the newest first. Undo returns the settings
        to the state before a change. It never changes an API key.
      </p>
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
                    <td>{new Date(entry.changed_at).toLocaleString()}</td>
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
      client.setQueryData(keys.settings, result);
      await client.invalidateQueries({ queryKey: keys.settingsHistory });
      onClose();
    },
  });
  const changes = changesUnder(data.settings, entry.before, [
    ...SETTING_NAMES,
  ]).map((c) => ({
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
            : (formatSetting(path, value) ?? formatValue(value))
        }
      />
      <ErrorMessage error={restore.error} />
    </Dialog>
  );
}

// ---------------------------------------------------------------- prompts

const PROMPT_FIELDS: {
  name: PromptName;
  label: string;
  help: string;
}[] = [
  {
    name: "review_prompt",
    label: "Review prompt",
    help: "The request text of each review turn. An agent definition can replace it for one agent.",
  },
  {
    name: "summary_instructions",
    label: "Summary instructions",
    help: "The instructions of the summary model when it compacts the history of an agent. The app always adds the size limit. An agent definition can replace it for one agent.",
  },
];

/** The review prompt and the summary instructions of all agents (task-26). */
function PromptSettings({ data }: { data: SettingsResponse }) {
  const patch = usePatch();
  const [values, setValues] = useState<Record<PromptName, string | null>>({
    review_prompt: data.settings.review_prompt,
    summary_instructions: data.settings.summary_instructions,
  });
  return (
    <FormSection
      legend="Prompts"
      paths={["review_prompt", "summary_instructions"]}
    >
      <p className="help">
        Each text replaces the built-in default for all agents. When a text is
        not set, the agents use the built-in default.
      </p>
      {PROMPT_FIELDS.map(({ name, label, help }) => (
        <Field key={name} path={name} label={label} help={help}>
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

function PromptCache({ data }: { data: SettingsResponse }) {
  const patch = usePatch();
  const table = useQuery(cacheLifetimesQuery());
  const stored = data.settings.cache_lifetime_overrides;
  const [text, setText] = useState(
    stored ? JSON.stringify(stored, null, 2) : "",
  );
  const [parseError, setParseError] = useState<string | null>(null);
  const [tableOpen, setTableOpen] = useState(false);
  const lifetimes = table.data?.lifetimes ?? [];
  const value = data.settings.default_cache_lifetime ?? "";
  return (
    <FormSection
      legend="Prompt cache"
      paths={["default_cache_lifetime", "cache_lifetime_overrides"]}
    >
      <p className="help">
        The cache lifetime is how long the provider keeps the prompt cache of an
        agent. A longer lifetime keeps the cache warm for agents that run less
        often, but a cache write can cost more.
      </p>
      <Field
        path="default_cache_lifetime"
        label="Default cache lifetime"
        help="For agents whose definition sets no cache lifetime. It applies only to models that support it. Other models use the provider default."
      >
        <select
          id="default_cache_lifetime"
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
      <Field
        path="cache_lifetime_overrides"
        label="Lifetime table overrides"
        help={
          <>
            JSON, keyed by <code>&lt;provider&gt;:&lt;model&gt;</code>. An entry
            adds a model to the built-in table or replaces its entry.{" "}
            <code>form</code> is <code>openai_ttl</code> (GPT-5.6 and later),{" "}
            <code>openai_retention</code> (earlier OpenAI models, provider{" "}
            <code>openai</code> only) or <code>anthropic_cache_control</code>{" "}
            (Anthropic models on OpenRouter). <code>lifetimes</code> maps each
            lifetime to the cache-write rate as a multiple of the input rate.{" "}
            <code>default</code> is the lifetime when the request names none.{" "}
            <code>default_needs_markers</code> is true when the provider caches
            with the default only at cache markers (Anthropic). An entry with no
            lifetimes removes the choice for a model.
          </>
        }
      >
        <textarea
          id="cache_lifetime_overrides"
          rows={6}
          placeholder={OVERRIDE_EXAMPLE}
          value={text}
          onChange={(e) => {
            setText(e.target.value);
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
          if (text.trim()) {
            try {
              overrides = JSON.parse(text) as Record<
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
      <SettingsError error={patch.error} />
      {table.data ? (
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
