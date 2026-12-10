import { useQuery } from "@tanstack/react-query";
import { librarySkillsQuery } from "../../../api/queries";
import { useState } from "react";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { ModelSuggestions } from "../../../components/ModelSuggestions";
import { FormSection } from "../../../components/defaults";
import { Field } from "../../../components/fields";
import { fieldProps, helpId } from "../../../components/helpProps";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import {
  DECISION_PROVIDERS,
  type DecisionModelRef,
  type Provider,
  type ScopedSettings,
  type SettingName,
} from "../../../api/types";
import { PROVIDER_NAMES, has, hasAny, numberText, text } from "../model";
import { usePatch } from "../usePatch";
import { SettingsError } from "../SettingsForm";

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
export function AgentModels({ data }: { data: ScopedSettings }) {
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
