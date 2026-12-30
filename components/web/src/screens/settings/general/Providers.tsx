import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useState } from "react";
import { api } from "../../../api/client";
import {
  PROVIDERS,
  type Provider,
  type ScopedSettings,
} from "../../../api/types";
import { budgetsTodayQuery } from "../../../api/usage";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { Toggletip } from "../../../components/Explain";
import { ProviderSpend } from "../../../components/ProviderSpend";
import { helpContent } from "../../../components/helpProps";
import { Dialog, Icon, StatusChip } from "../../../components/ui";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { ago, when } from "../../inspect/format";
import { PROVIDER_NAMES, has, text } from "../model";
import { HiddenHelp, NumberSetting, SettingCard } from "../parts";
import { settingsSaved } from "../usePatch";

const SOURCE_TEXT = {
  settings: "Set here",
  environment: "From the environment variable",
  options: "From the app options",
} as const;

const DEFAULT_KEY_TEXT = {
  environment: "the key from the environment variable",
  options: "the key from the app options",
} as const;

/** General > Providers: the API keys, the credit warning and the
 * provider spend. */
export function Providers({ data }: { data: ScopedSettings }) {
  return (
    <>
      <SettingCard title={SECTION.keys.title} help={SECTION.keys.intro}>
        {PROVIDERS.map((provider) => (
          <ApiKey key={provider} provider={provider} data={data} />
        ))}
      </SettingCard>
      {has(data, "low_credit_threshold_usd") ? (
        <SettingCard
          title={SECTION.creditWarning.title}
          help={SECTION.creditWarning.intro}
        >
          <NumberSetting
            path="low_credit_threshold_usd"
            stored={data.settings.low_credit_threshold_usd}
            defaultValue={data.defaults.low_credit_threshold_usd}
            change={(low_credit_threshold_usd) => ({
              low_credit_threshold_usd,
            })}
            min={0}
            step="any"
          />
          <CreditBalance />
        </SettingCard>
      ) : null}
      {has(data, "spend_difference_usd") ? (
        <SettingCard title={SECTION.providerSpend.title}>
          <NumberSetting
            path="spend_difference_usd"
            stored={data.settings.spend_difference_usd}
            defaultValue={data.defaults.spend_difference_usd}
            change={(spend_difference_usd) => ({ spend_difference_usd })}
            min={0}
            step="any"
          />
          <ProviderSpend days={7} />
        </SettingCard>
      ) : null}
    </>
  );
}

/** One provider: the masked key with Replace and Remove, or the input of a
 * new key. The API never returns the key, only its last characters. */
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
  const [replacing, setReplacing] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const labelId = useId();
  const save = useMutation({
    scope: { id: "settings" },
    mutationFn: () => api.setKey(provider, value.trim()),
    onSuccess: async (result) => {
      setValue("");
      setReplacing(false);
      await settingsSaved(client, result);
    },
  });
  const remove = useMutation({
    scope: { id: "settings" },
    mutationFn: () => api.deleteKey(provider),
    onSuccess: async (result) => {
      await settingsSaved(client, result);
    },
  });
  const name = PROVIDER_NAMES[provider];
  const path = `api_key.${provider}`;
  const defaultText = info.default_source
    ? DEFAULT_KEY_TEXT[info.default_source]
    : "no key";
  const entering = replacing || !info.set;
  return (
    <form
      className="field setting-field"
      aria-label={`${name} API key`}
      onSubmit={(e) => {
        e.preventDefault();
        if (value.trim()) save.mutate();
      }}
    >
      <div className="field-label">
        {entering ? (
          <label htmlFor={`key-${provider}`}>{text(path).label}</label>
        ) : (
          <span className="setting-label" id={labelId}>
            {text(path).label}
          </span>
        )}
        <Toggletip name={text(path).label}>{helpContent(text(path))}</Toggletip>
      </div>
      <div className="setting-control">
        {entering ? (
          <>
            <input
              id={`key-${provider}`}
              type="password"
              autoComplete="off"
              autoFocus={replacing}
              aria-describedby={`${path}-help`}
              placeholder="Paste the API key"
              value={value}
              onChange={(e) => {
                setValue(e.target.value);
              }}
            />
            {replacing || value ? (
              <button
                type="button"
                onClick={() => {
                  setValue("");
                  setReplacing(false);
                  save.reset();
                }}
              >
                Cancel
              </button>
            ) : null}
            <button
              type="submit"
              className="primary"
              disabled={!value.trim() || save.isPending}
              aria-busy={save.isPending}
            >
              Save key
            </button>
          </>
        ) : (
          <>
            <div
              className="key-box"
              role="group"
              aria-labelledby={labelId}
              aria-describedby={`${path}-help`}
              data-testid={`key-status-${provider}`}
            >
              <Icon name="lock" size={14} />
              <code>{info.hint ?? "(hidden)"}</code>
              {info.source === "settings" && info.saved_at ? (
                <span className="key-source" title={when(info.saved_at)}>
                  Saved {ago(info.saved_at)}
                </span>
              ) : info.source ? (
                <span className="key-source">{SOURCE_TEXT[info.source]}</span>
              ) : null}
            </div>
            <button
              type="button"
              aria-label={`Replace the ${name} key`}
              onClick={() => {
                setReplacing(true);
              }}
            >
              Replace
            </button>
            {info.source === "settings" ? (
              <button
                type="button"
                className="danger"
                aria-label={`Remove the ${name} key`}
                onClick={() => {
                  setConfirmRemove(true);
                }}
              >
                Remove
              </button>
            ) : null}
          </>
        )}
      </div>
      <HiddenHelp path={path} defaultText={defaultText} />
      <ErrorMessage error={save.error ?? remove.error} />
      {confirmRemove ? (
        <Dialog
          label={`Remove the ${name} key`}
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
            The app deletes the {name} key set here. It then uses {defaultText}.
          </p>
        </Dialog>
      ) : null}
    </form>
  );
}

/** The last credit balance of the OpenRouter account. */
function CreditBalance() {
  const budgets = useQuery(budgetsTodayQuery());
  const credit = budgets.data?.credit;
  if (!credit) return null;
  const balance =
    credit.balance_usd === null
      ? "not read yet"
      : `${credit.balance_usd.toFixed(2)} USD`;
  return (
    <p className="muted setting-note" role="status">
      OpenRouter credit: {balance}{" "}
      {credit.low ? <StatusChip tone="warning">low</StatusChip> : null}
      {credit.error ? ` (last read failed: ${credit.error})` : ""}
    </p>
  );
}
