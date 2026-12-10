import { useState } from "react";
import { FormSection } from "../../../components/defaults";
import { Field } from "../../../components/fields";
import { fieldProps, helpId } from "../../../components/helpProps";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import {
  DECISION_PROVIDERS,
  type ModelRef,
  type Provider,
  type ScopedSettings,
} from "../../../api/types";
import { PROVIDER_NAMES, has, text } from "../model";
import { usePatch } from "../usePatch";
import { SettingsError } from "../SettingsForm";

export function DecisionModels({ data }: { data: ScopedSettings }) {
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
