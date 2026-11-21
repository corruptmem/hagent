import { createContext, useContext, type ReactNode } from "react";
import { getPath, leafPaths } from "../definition";

/**
 * The defaults of a form, for the "modified" mark and the reset actions.
 *
 * A form puts its current values and its defaults in a `DefaultsProvider`.
 * Each `Field`, `Checkbox` and `FormSection` inside it then reads the value
 * and the default at its `path`. When they differ, it shows a mark, the
 * default in the help text, and a reset button. A reset first opens a
 * confirmation dialog that lists each change. `apply` then receives the
 * paths and a copy of the values with the defaults in place.
 */
export interface DefaultsSource {
  /** The current values. The root of each `path`. */
  values: unknown;
  /** The default values, with the same shape. */
  defaults: unknown;
  /** Make the reset. It runs after the person confirms. */
  apply: (paths: string[], next: unknown) => void | Promise<void>;
  /** Text for a default value in the help text and the dialog. */
  format?: (path: string, value: unknown) => string | undefined;
  /** Text for the dialog, for example how to undo the reset. */
  note?: ReactNode;
  /** true while a reset runs. The reset buttons are then disabled. */
  busy?: boolean;
}

export const DefaultsContext = createContext<{
  source: DefaultsSource;
  request: (paths: string[], name: string) => void;
} | null>(null);

/** Deep equality for JSON values. Object key order does not matter. */
export function sameValue(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (
    a === null ||
    b === null ||
    typeof a !== "object" ||
    typeof b !== "object"
  )
    return false;
  if (Array.isArray(a) !== Array.isArray(b)) return false;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((v, i) => sameValue(v, b[i]));
  }
  const ra = a as Record<string, unknown>;
  const rb = b as Record<string, unknown>;
  const keys = new Set([...Object.keys(ra), ...Object.keys(rb)]);
  return [...keys].every((k) => sameValue(ra[k], rb[k]));
}

/** The default text of a value. */
export function formatValue(value: unknown): string {
  if (value === null || value === undefined) return "not set";
  if (typeof value === "boolean") return value ? "on" : "off";
  if (typeof value === "string") return value === "" ? "empty" : shorten(value);
  if (typeof value === "number") return String(value);
  if (Array.isArray(value)) {
    if (value.length === 0) return "none";
    if (value.every((v) => typeof v !== "object" || v === null))
      return shorten(value.map((v) => formatValue(v)).join(", "));
    return value.length === 1 ? "1 entry" : `${value.length} entries`;
  }
  if (typeof value === "object" && Object.keys(value).length === 0)
    return "none";
  return shorten(JSON.stringify(value));
}

function shorten(text: string): string {
  return text.length > 120 ? `${text.slice(0, 117)}…` : text;
}

/** The changed leaves under `paths`: path, current value, default. */
export function changesUnder(
  values: unknown,
  defaults: unknown,
  paths: string[],
): { path: string; old: unknown; new: unknown }[] {
  const out: { path: string; old: unknown; new: unknown }[] = [];
  const seen = new Set<string>();
  for (const path of paths) {
    const current = getPath(values, path);
    const target = getPath(defaults, path);
    const leaves = new Set([
      ...leafPaths(current, path),
      ...leafPaths(target, path),
    ]);
    if (leaves.size === 0) leaves.add(path);
    for (const leaf of leaves) {
      if (seen.has(leaf)) continue;
      seen.add(leaf);
      const old = getPath(values, leaf);
      const next = getPath(defaults, leaf);
      if (!sameValue(old, next)) out.push({ path: leaf, old, new: next });
    }
  }
  return out;
}

export interface DefaultState {
  modified: boolean;
  defaultText: string;
  reset: () => void;
  busy: boolean;
}

/**
 * The default state of one path, or `null` outside a `DefaultsProvider`
 * or when the defaults have no value at the path.
 */
export function useDefault(
  paths: string | string[],
  name: string,
): DefaultState | null {
  const context = useContext(DefaultsContext);
  if (!context) return null;
  const list = Array.isArray(paths) ? paths : [paths];
  const { source, request } = context;
  if (list.every((p) => getPath(source.defaults, p) === undefined)) return null;
  const first = list[0] ?? "";
  return {
    modified: list.some(
      (p) => !sameValue(getPath(source.values, p), getPath(source.defaults, p)),
    ),
    defaultText:
      source.format?.(first, getPath(source.defaults, first)) ??
      formatValue(getPath(source.defaults, first)),
    reset: () => {
      request(list, name);
    },
    busy: source.busy ?? false,
  };
}
