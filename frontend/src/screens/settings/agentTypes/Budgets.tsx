import { useState } from "react";
import { FormSection } from "../../../components/defaults";
import { Field } from "../../../components/fields";
import { fieldProps, helpId } from "../../../components/helpProps";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { type ScopedSettings, type SettingName } from "../../../api/types";
import { has, numberText, text } from "../model";
import { usePatch } from "../usePatch";
import { SettingsError } from "../SettingsForm";

/** The budget fields, in display order. */
const BUDGET_FIELDS: readonly SettingName[] = [
  "daily_budget_usd",
  "agent_daily_budget_usd",
];

/** The budgets of the agent type. */
export function Budgets({ data }: { data: ScopedSettings }) {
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
