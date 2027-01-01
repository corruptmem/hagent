/**
 * The controls for the skills and the settings of the template of a machine
 * (TASK-297.1). The New machine agent page and the panels of an agent use them.
 * Each text comes from the manifest of an image, which nobody checked: it shows as
 * plain text, cut at a length.
 */
import { useQueries } from "@tanstack/react-query";
import { useId, type ReactNode } from "react";
import type { TemplateSetting, TemplateSkill } from "../../api/machineNew";
import { modelCatalogueQuery } from "../../api/queries";
import {
  PROVIDERS,
  type MachineTemplate,
  type TemplateValue,
} from "../../api/types";
import { nameText } from "../../components/plainText";
import { TEMPLATE_TEXT as TEXT } from "../../help";
import {
  LABEL,
  TEXT_MAX,
  skillOn,
  skillTitle,
  type PickSetting,
} from "./templateChoices";
import "./templateOptions.css";

const EFFORTS = ["minimal", "low", "medium", "high"];

/** The skills of the template, each with a switch. */
export function TemplateSkills({
  skills,
  choices,
  busy = null,
  onTurn,
}: {
  skills: readonly TemplateSkill[];
  choices: MachineTemplate;
  /** The skill whose save runs. The other switches wait. */
  busy?: string | null;
  onTurn: (name: string, on: boolean) => void;
}) {
  return (
    <ul className="skill-list template-skills" aria-label={TEXT.skills}>
      {skills.map((skill) => {
        const on = skillOn(skill, choices);
        return (
          <li key={skill.name} aria-busy={busy === skill.name}>
            <div className="skill-text">
              <span className="skill-name">
                <span className="template-title">{skillTitle(skill)}</span>
                {skill.title ? <code>{skill.name}</code> : null}
              </span>
              {skill.description ? (
                <span className="skill-help">
                  {nameText(skill.description, TEXT_MAX)}
                </span>
              ) : null}
            </div>
            <label className="switch">
              <input
                type="checkbox"
                role="switch"
                aria-label={`${skillTitle(skill)} on`}
                checked={on}
                disabled={busy !== null}
                onChange={() => {
                  onTurn(skill.name, !on);
                }}
              />
            </label>
          </li>
        );
      })}
    </ul>
  );
}

/** One setting: the label, the help text and its control. `children` gets the
 * attributes that join the control to these texts. */
export function SettingRow({
  setting,
  note,
  busy = false,
  children,
  status,
}: {
  setting: TemplateSetting;
  /** What the chosen value means, or the limits of the value. */
  note?: string | null;
  busy?: boolean;
  status?: string;
  children: (ids: { id: string; "aria-describedby": string }) => ReactNode;
}) {
  const id = useId();
  return (
    <li
      className={
        setting.type === "toggle"
          ? "template-setting template-toggle"
          : "template-setting"
      }
      aria-busy={busy}
    >
      <div className="template-setting-text">
        <label className="template-title" htmlFor={id}>
          {nameText(setting.label, LABEL)}
        </label>
        <div id={`${id}-help`} className="template-setting-help">
          {setting.help ? <p>{nameText(setting.help, TEXT_MAX)}</p> : null}
        </div>
      </div>
      {children({ id, "aria-describedby": `${id}-help ${id}-note` })}
      <p id={`${id}-note`} className="template-setting-help">
        {note ?? ""}
      </p>
      {status === undefined ? null : (
        <p className="meta template-setting-status" role="status">
          {status}
        </p>
      )}
    </li>
  );
}

export function PickControl({
  setting,
  value,
  disabled = false,
  onPick,
  ...ids
}: {
  setting: PickSetting;
  value: TemplateValue;
  disabled?: boolean;
  onPick: (value: TemplateValue) => void;
  id: string;
  "aria-describedby": string;
}) {
  if (setting.type === "toggle")
    return (
      <span className="switch">
        <input
          {...ids}
          type="checkbox"
          role="switch"
          checked={value === true}
          disabled={disabled}
          onChange={(e) => {
            onPick(e.target.checked);
          }}
        />
      </span>
    );
  const chosen = typeof value === "string" ? value : "";
  return (
    <select
      {...ids}
      value={chosen}
      disabled={disabled}
      onChange={(e) => {
        // "" can be a value of a choice. For a model and an effort, it is no value.
        const none = setting.type !== "choice" && e.target.value === "";
        onPick(none ? null : e.target.value);
      }}
    >
      {setting.type === "choice" ? (
        setting.choices.map((choice) => (
          <option key={choice.value} value={choice.value}>
            {nameText(choice.label, LABEL)}
            {choice.value === setting.default ? ` (${TEXT.default})` : ""}
          </option>
        ))
      ) : (
        <>
          {/* With a default in the manifest, "no value" is no choice. */}
          {setting.default === null || value === null ? (
            <option value="">{TEXT.agentChooses}</option>
          ) : null}
          {setting.type === "effort" ? (
            EFFORTS.map((effort) => (
              <option key={effort} value={effort}>
                {effort}
                {effort === setting.default ? ` (${TEXT.default})` : ""}
              </option>
            ))
          ) : (
            <ModelOptions chosen={chosen} fallback={setting.default} />
          )}
        </>
      )}
    </select>
  );
}

/** The models that a machine agent may use now, and the chosen one in any case. */
function ModelOptions({
  chosen,
  fallback,
}: {
  chosen: string;
  fallback: string | null;
}) {
  const lists = useQueries({
    queries: PROVIDERS.map((p) => modelCatalogueQuery(p)),
  });
  const groups = PROVIDERS.map((provider, index) => ({
    provider,
    keys: (lists[index]?.data?.models ?? [])
      .filter((m) =>
        m.allowed_kinds ? m.allowed_kinds.includes("machine") : m.allowed,
      )
      .filter((m) => m.price_known && m.has_key !== false)
      .map((m) => `${provider}/${m.model}`),
  })).filter((g) => g.keys.length);
  const known = new Set(groups.flatMap((g) => g.keys));
  const others = [...new Set([chosen, fallback ?? ""])].filter(
    (key) => key !== "" && !known.has(key),
  );
  const loading = lists.some((l) => l.isPending);
  const option = (key: string, note = "") => (
    <option key={key} value={key}>
      {nameText(key)}
      {key === fallback ? ` (${TEXT.default})` : ""}
      {note}
    </option>
  );
  return (
    <>
      {others.map((key) => option(key, loading ? "" : TEXT.notAvailable))}
      {groups.map((g) => (
        <optgroup key={g.provider} label={g.provider}>
          {g.keys.map((key) => option(key))}
        </optgroup>
      ))}
    </>
  );
}
