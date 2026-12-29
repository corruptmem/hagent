/** Helpers of the settings pages: the help text and the text of a setting
 * value. */
import { SETTINGS_FIELDS } from "../../help";
import type { Provider, ScopedSettings, SettingName } from "../../api/types";

/** The help module entry of a settings field. */
export function text(path: string) {
  const entry = Object.hasOwn(SETTINGS_FIELDS, path)
    ? SETTINGS_FIELDS[path]
    : undefined;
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

function count(n: number, one: string, many: string): string {
  return `${n} ${n === 1 ? one : many}`;
}

/** The text of a setting value in help texts and dialogs. */
export function formatSetting(
  path: string,
  value: unknown,
): string | undefined {
  if (path === "price_overrides" && value && typeof value === "object")
    return Object.keys(value).length
      ? count(Object.keys(value).length, "override", "overrides")
      : "no overrides";
  if (path === "model_labels" && value && typeof value === "object")
    return Object.keys(value).length
      ? count(Object.keys(value).length, "label", "labels")
      : "no labels";
  if (path === "cache_lifetime_overrides" && value && typeof value === "object")
    return Object.keys(value).length
      ? count(Object.keys(value).length, "override", "overrides")
      : "the built-in table";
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
  return undefined;
}

export function numberText(value: number | null): string {
  return value === null ? "" : String(value);
}
