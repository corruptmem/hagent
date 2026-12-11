import { useQueries } from "@tanstack/react-query";
import { useState } from "react";
import { modelCatalogueQuery } from "../../../api/queries";
import {
  DECISION_PROVIDERS,
  PROVIDERS,
  type DecisionModelRef,
  type ModelRef,
  type Provider,
  type ScopedSettings,
} from "../../../api/types";
import { sameValue } from "../../../components/defaultsContext";
import { Toggletip } from "../../../components/Explain";
import { helpContent, helpId } from "../../../components/helpProps";
import { ModelSuggestions } from "../../../components/ModelSuggestions";
import { NOTES, SETTINGS_SECTIONS as SECTION } from "../../../help";
import { PROVIDER_NAMES, formatSetting, has, hasAny, text } from "../model";
import { SelfSaving, SettingCard } from "../parts";
import { usePatch } from "../usePatch";
import { JobModels } from "./JobModels";
import { ModelSet, type ModelChip } from "./ModelSet";
import {
  ANY_MODEL,
  parseDecisionModel,
  parsePattern,
  splitPattern,
} from "./modelEntries";

/** The models that the agents of the type may use, the models of their
 * jobs and their decision models. */
export function ModelsPage({ data }: { data: ScopedSettings }) {
  return (
    <>
      {hasAny(data, ["allowed_models", "refusal_fallback_model"]) ? (
        <SettingCard title={SECTION.models.title} help={SECTION.models.intro}>
          {has(data, "allowed_models") ? <AllowedModels data={data} /> : null}
          {has(data, "refusal_fallback_model") ? (
            <RefusalFallback data={data} />
          ) : null}
        </SettingCard>
      ) : null}
      {has(data, "job_models") ? <JobModels data={data} /> : null}
      {has(data, "decision_models") ? (
        <SettingCard
          title={SECTION.decisionModels.title}
          help={helpContent(text("decision_models"))}
        >
          <DecisionModels data={data} />
        </SettingCard>
      ) : null}
    </>
  );
}

/** The model keys of the catalogue, for the box of the allowed models. */
function KeySuggestions({ id }: { id: string }) {
  const lists = useQueries({
    queries: PROVIDERS.map((p) => modelCatalogueQuery(p)),
  });
  return (
    <datalist id={id}>
      {PROVIDERS.flatMap((provider, index) =>
        (lists[index]?.data?.models ?? []).map((m) => (
          <option key={`${provider}/${m.model}`}>
            {`${provider}/${m.model}`}
          </option>
        )),
      )}
    </datalist>
  );
}

function AllowedModels({ data }: { data: ScopedSettings }) {
  const stored = data.settings.allowed_models;
  return (
    <ModelSet<string>
      path="allowed_models"
      // An older app can hold an empty list. It also means each model.
      stored={stored?.length ? stored : null}
      defaultValue={data.defaults.allowed_models ?? [ANY_MODEL]}
      defaultText="each model"
      chip={(entry) => ({ key: entry, ...splitPattern(entry) })}
      parse={parsePattern}
      // "*" allows each model, so it is never beside another pattern.
      add={(list, entry) =>
        entry === ANY_MODEL
          ? [entry]
          : [...list.filter((e) => e !== ANY_MODEL), entry]
      }
      remove={(list, index) => {
        const next = list.filter((_, i) => i !== index);
        return next.length ? next : [ANY_MODEL];
      }}
      change={(allowed_models) => ({ allowed_models })}
      placeholder={NOTES.modelAdd}
      suggestions={(id) => <KeySuggestions id={id} />}
    />
  );
}

function decisionChip(ref: ModelRef): ModelChip {
  return {
    key: `${ref.provider}:${ref.model}`,
    provider: ref.provider,
    model: ref.model,
  };
}

function DecisionModels({ data }: { data: ScopedSettings }) {
  const defaults = data.defaults.decision_models ?? [];
  return (
    <ModelSet<ModelRef>
      path="decision_models"
      stored={data.settings.decision_models}
      defaultValue={defaults}
      defaultText={
        formatSetting("decision_models", defaults) ?? "built-in list only"
      }
      fixed={data.built_in_decision_models.map(decisionChip)}
      chip={decisionChip}
      parse={parseDecisionModel}
      change={(decision_models) => ({ decision_models })}
      placeholder={NOTES.decisionAdd}
      bare
    />
  );
}

type Fallback = DecisionModelRef | "off";

/** The refusal fallback model of code agents: a switch and a model. */
function RefusalFallback({ data }: { data: ScopedSettings }) {
  const path = "refusal_fallback_model";
  const patch = usePatch();
  const defaultValue: Fallback = data.defaults.refusal_fallback_model ?? "off";
  const stored = data.settings.refusal_fallback_model;
  const current = stored ?? defaultValue;
  const [draft, setDraft] = useState<{
    on: boolean;
    provider: Provider;
    model: string;
  } | null>(null);
  // The model to show while the fallback is off: the default one.
  const shown =
    current !== "off" ? current : defaultValue !== "off" ? defaultValue : null;
  const value = draft ?? {
    on: current !== "off",
    provider: shown?.provider ?? "openrouter",
    model: shown?.model ?? "",
  };
  const next: Fallback = value.on
    ? { provider: value.provider, model: value.model.trim() }
    : "off";
  const send = (fallback: Fallback | null) => {
    patch.mutate(
      {
        refusal_fallback_model:
          fallback === null || sameValue(fallback, defaultValue)
            ? null
            : fallback,
      },
      {
        onSuccess: () => {
          setDraft(null);
        },
      },
    );
  };
  return (
    <SelfSaving
      path={path}
      bare
      defaultText={formatSetting(path, defaultValue) ?? ""}
      dirty={!sameValue(next, current) && (next === "off" || next.model !== "")}
      modified={stored !== null && !sameValue(stored, defaultValue)}
      busy={patch.isPending}
      error={patch.error}
      onSave={() => {
        send(next);
      }}
      onRevert={() => {
        send(null);
      }}
    >
      <div className="setting-check">
        <label className="checkbox">
          <input
            type="checkbox"
            aria-describedby={helpId(path)}
            checked={value.on}
            disabled={patch.isPending}
            onChange={(e) => {
              setDraft({ ...value, on: e.target.checked });
            }}
          />
          Use a refusal fallback model
        </label>
        <Toggletip name={text(path).label}>
          {helpContent(text(path))} Default: {formatSetting(path, defaultValue)}
          .
        </Toggletip>
      </div>
      <div className="model-fields">
        <select
          aria-label="Refusal fallback provider"
          aria-describedby={helpId(path)}
          disabled={!value.on || patch.isPending}
          value={value.provider}
          onChange={(e) => {
            // A model ID of one provider is no model ID of another.
            setDraft({
              ...value,
              provider: e.target.value as Provider,
              model: "",
            });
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
          aria-describedby={helpId(path)}
          className="mono"
          list="refusal-fallback-models"
          disabled={!value.on || patch.isPending}
          value={value.model}
          onChange={(e) => {
            setDraft({ ...value, model: e.target.value });
          }}
        />
        <ModelSuggestions
          id="refusal-fallback-models"
          provider={value.provider}
        />
      </div>
    </SelfSaving>
  );
}
