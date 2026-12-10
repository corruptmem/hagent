/**
 * The scopes of the settings (TASK-208.4). The API stores a harness
 * setting as `<kind>.<name>` and a general setting by its name. The
 * Settings screen shows one sidebar group per scope. Its pages read a view of
 * one scope with the plain names (`scopeView`), and send their changes with
 * the stored names (`scopedChanges`). The list of scopes and their names
 * comes from the API: no kind name is in this file.
 */
import type {
  ScopedSettings,
  SettingName,
  SettingValues,
  SettingsResponse,
  SettingsScope,
} from "../../api/types";

/** The scope of the settings that are not harness settings. */
export const GENERAL = "general";

/** The prefix of the stored names of `scope`: "" for the general scope. */
function prefix(scope: SettingsScope): string {
  return scope.scope === GENERAL ? "" : `${scope.scope}.`;
}

/** The plain name of a stored name of `scope`. */
export function plainName(scope: SettingsScope, stored: string): string {
  const head = prefix(scope);
  return head && stored.startsWith(head) ? stored.slice(head.length) : stored;
}

/** The stored name of the plain name `name` of `scope`. */
export function storedName(scope: SettingsScope, name: string): string {
  return `${prefix(scope)}${name}`;
}

/** The plain name of any stored name: the part after the first dot. */
export function baseName(stored: string): string {
  const dot = stored.indexOf(".");
  return dot < 0 ? stored : stored.slice(dot + 1);
}

/** The scope `id`, else the first scope. */
export function findScope(
  data: SettingsResponse,
  id: string | undefined,
): SettingsScope | undefined {
  return data.scopes.find((s) => s.scope === id) ?? data.scopes[0];
}

/** The view of `scope`: its values and defaults by plain name. */
export function scopeView(
  data: SettingsResponse,
  scope: SettingsScope,
): ScopedSettings {
  const settings: Record<string, unknown> = {};
  const defaults: Record<string, unknown> = {};
  const names: string[] = [];
  for (const stored of scope.settings) {
    const name = plainName(scope, stored);
    names.push(name);
    settings[name] = data.settings[stored] ?? null;
    defaults[name] = data.defaults[stored] ?? null;
  }
  return {
    keys: data.keys,
    settings: settings as unknown as SettingValues,
    defaults: defaults as unknown as SettingValues,
    scope,
    names: names as SettingName[],
    built_in_decision_models: data.built_in_decision_models,
    model_label_suggestions: data.model_label_suggestions ?? {},
  };
}

/** The view of the harness `kind`, or undefined when the API has no such
 * scope. */
export function harnessView(
  data: SettingsResponse,
  kind: string,
): ScopedSettings | undefined {
  const scope = data.scopes.find((s) => s.scope === kind);
  return scope ? scopeView(data, scope) : undefined;
}

/** The changes of a section with the stored names. A name that `scope`
 * does not hold is left out: a section can send each of its fields, and
 * only the fields of the scope go to the API. */
export function scopedChanges(
  view: ScopedSettings,
  changes: Partial<Record<string, unknown>>,
): Record<string, unknown> {
  const names = new Set<string>(view.names);
  return Object.fromEntries(
    Object.entries(changes)
      .filter(([name]) => names.has(name))
      .map(([name, value]) => [storedName(view.scope, name), value]),
  );
}
