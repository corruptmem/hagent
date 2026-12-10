/** Helpers of the settings pages: the help text, the value in use and the
 * text of a setting value. */
import { SETTINGS_FIELDS } from "../../help";
import type {
  DecisionModelRef,
  ModelRef,
  Provider,
  ScopedSettings,
  SettingName,
  SettingValues,
} from "../../api/types";

/** The help module entry of a settings field. */
export function text(path: string) {
  const entry = SETTINGS_FIELDS[path];
  if (!entry) throw new Error(`no help text for ${path} in src/help.ts`);
  return entry;
}

export const PROVIDER_NAMES: Record<Provider, string> = {
  openai: "OpenAI",
  openrouter: "OpenRouter",
  anthropic: "Anthropic",
};

/** True when the scope holds the setting `name`. */
export function has(data: ScopedSettings, name: SettingName): boolean {
  return data.names.includes(name);
}

/** True when the scope holds one of `names`. */
export function hasAny(
  data: ScopedSettings,
  names: readonly SettingName[],
): boolean {
  return names.some((n) => has(data, n));
}

/** The paths of `paths` whose setting the scope holds. */
export function inScope(
  data: ScopedSettings,
  paths: readonly string[],
): string[] {
  return paths.filter((p) => has(data, p.split(".")[0] as SettingName));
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
export function effective(data: ScopedSettings): SettingValues {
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
export function markDefaults(data: ScopedSettings): SettingValues {
  const out = { ...data.defaults };
  for (const name of INHERITED) {
    (out as Record<string, unknown>)[name] = null;
  }
  return out;
}

/** The text of a setting value in help texts and dialogs. */
export function formatSetting(
  path: string,
  value: unknown,
): string | undefined {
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

function jobModelText(ref: ModelRef): string {
  const effort = ref.reasoning_effort ? `, effort ${ref.reasoning_effort}` : "";
  return `${ref.provider}:${ref.model}${effort}`;
}

export function numberText(value: number | null): string {
  return value === null ? "" : String(value);
}
