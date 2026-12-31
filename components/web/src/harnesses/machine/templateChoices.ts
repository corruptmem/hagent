/**
 * The choices of the operator for the template of a machine (TASK-297.1): the
 * definition field `machine.template`. The manifest of the image has the skills,
 * the settings and their defaults. It is untrusted: a name such as "constructor"
 * must not find a value of `Object.prototype`.
 */
import type {
  ImageManifest,
  TemplateSetting,
  TemplateSkill,
} from "../../api/machineNew";
import type {
  AgentDefinition,
  MachineTemplate,
  TemplateValue,
} from "../../api/types";
import { nameText } from "../../components/plainText";
import { TEMPLATE_TEXT as TEXT } from "../../help";

/** The longest label and the longest other text of a manifest. */
export const LABEL = 100;
export const TEXT_MAX = 1024;

export const NO_CHOICES: MachineTemplate = { skills: {}, settings: {} };

function own<T>(table: Record<string, T>, name: string): T | undefined {
  return Object.hasOwn(table, name) ? table[name] : undefined;
}

export const skillOn = (skill: TemplateSkill, choices: MachineTemplate) =>
  own(choices.skills, skill.name) ?? skill.default;

/** The chosen value of a setting. Undefined: the default applies. */
export const choiceOf = (setting: TemplateSetting, choices: MachineTemplate) =>
  own(choices.settings, setting.key);

export function valueOf(
  setting: TemplateSetting,
  choices: MachineTemplate,
): TemplateValue {
  const value = choiceOf(setting, choices);
  return value === undefined ? setting.default : value;
}

export const withSkill = (
  choices: MachineTemplate,
  name: string,
  on: boolean,
): MachineTemplate => ({
  ...choices,
  skills: { ...choices.skills, [name]: on },
});

/** Undefined takes the choice away: the default applies again. */
export function withValue(
  choices: MachineTemplate,
  key: string,
  value: TemplateValue | undefined,
): MachineTemplate {
  const settings = Object.fromEntries(
    Object.entries(choices.settings).filter(([name]) => name !== key),
  );
  if (value !== undefined) settings[key] = value;
  return { ...choices, settings };
}

/** Only what differs from the defaults of the manifest. The definition holds no
 * default, and no entry that the image does not have. */
export function onlyChosen(
  manifest: ImageManifest,
  choices: MachineTemplate,
): MachineTemplate {
  const skills = manifest.skills
    .filter((s) => skillOn(s, choices) !== s.default)
    .map((s) => [s.name, !s.default] as const);
  const settings = manifest.settings
    .filter((s) => valueOf(s, choices) !== s.default)
    .map((s) => [s.key, valueOf(s, choices)] as const);
  return {
    skills: Object.fromEntries(skills),
    settings: Object.fromEntries(settings),
  };
}

/** One change of the choices of an agent, for `changeDefinition`. */
export const changeChoices =
  (
    manifest: ImageManifest,
    change: (choices: MachineTemplate) => MachineTemplate,
  ) =>
  (definition: AgentDefinition): AgentDefinition => ({
    ...definition,
    machine: {
      ...definition.machine,
      template: onlyChosen(
        manifest,
        change(definition.machine.template ?? NO_CHOICES),
      ),
    },
  });

/** The labels of the choices for an error of the app. */
export function choiceLabels(
  manifest: ImageManifest | null,
): Record<string, string> {
  if (!manifest) return {};
  return Object.fromEntries([
    ...manifest.skills.map((s) => [
      `machine.template.skills.${s.name}`,
      s.title || s.name,
    ]),
    ...manifest.settings.map((s) => [
      `machine.template.settings.${s.key}`,
      s.label,
    ]),
  ]) as Record<string, string>;
}

/** The value of a typed text. An empty field is the default. A text that is no
 * number goes to the app as it is: the app tells what is wrong. */
export function typedValue(
  setting: TemplateSetting,
  text: string,
): TemplateValue | undefined {
  if (setting.type !== "number") return text === "" ? undefined : text;
  if (!text.trim()) return undefined;
  const value = Number(text);
  return Number.isFinite(value) ? value : text;
}

/** The attributes of the field of a text or a number. */
export const inputOf = (setting: TemplateSetting) =>
  setting.type === "number"
    ? { type: "number", step: setting.integer ? 1 : "any" }
    : { type: "text", maxLength: 1000 };

/** Why the app would refuse the number, or null. */
export function numberProblem(
  setting: TemplateSetting,
  text: string,
): string | null {
  if (setting.type !== "number" || !text.trim()) return null;
  const value = Number(text);
  const { min, max } = setting;
  if (!Number.isFinite(value)) return "Give a number.";
  if (setting.integer && !Number.isInteger(value))
    return "Give a whole number.";
  if (min !== null && value < min) return `Give at least ${String(min)}.`;
  if (max !== null && value > max) return `Give at most ${String(max)}.`;
  return null;
}

export const skillTitle = (skill: TemplateSkill) =>
  nameText(skill.title || skill.name, LABEL);

/** What the page tells about the value of a setting. */
export function settingNote(
  setting: TemplateSetting,
  value: TemplateValue,
): string | null {
  if (setting.type === "choice") {
    const hint = setting.choices.find((c) => c.value === value)?.hint;
    return hint ? nameText(hint, TEXT_MAX) : null;
  }
  if (setting.type === "number")
    return TEXT.range(setting.min, setting.max, setting.default);
  return null;
}

export type PickSetting = Extract<
  TemplateSetting,
  { type: "choice" | "toggle" | "model" | "effort" }
>;

/** A setting with a fixed set of values: a press or a pick is the whole edit. */
export const isPick = (setting: TemplateSetting): setting is PickSetting =>
  setting.type !== "text" && setting.type !== "number";
