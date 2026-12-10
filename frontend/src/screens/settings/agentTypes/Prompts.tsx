import { useState } from "react";
import { FormSection } from "../../../components/defaults";
import { Field, PromptField } from "../../../components/fields";
import { fieldProps } from "../../../components/helpProps";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { type PromptName, type ScopedSettings } from "../../../api/types";
import { has, hasAny, text } from "../model";
import { usePatch } from "../usePatch";
import { SettingsError } from "../SettingsForm";

const PROMPT_FIELDS: readonly PromptName[] = [
  "review_prompt",
  "summary_instructions",
];

/** The wake-up note (of conversation triggers without instructions) and
 * the summary instructions of all agents (task-26). */
export function PromptSettings({ data }: { data: ScopedSettings }) {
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
