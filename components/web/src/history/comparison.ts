/**
 * What a change of a definition or of the settings does (TASK-293.6): the
 * permissions that it gives and takes, and each field that differs.
 */
import { nameText } from "../components/plainText";
import { HISTORY_TEXT } from "../help";

export interface FieldView {
  path: string;
  label: string;
  /** The field says what an agent can do or spend. */
  permission: boolean;
  /** A list field: the items that come and go. */
  added?: string[];
  removed?: string[];
  /** Another field: the values. */
  from?: unknown;
  to?: unknown;
}

export interface Comparison {
  /** Permissions that the change gives. */
  back: string[];
  /** Permissions that the change takes. */
  gone: string[];
  /** Permissions that change with no clear direction. */
  changed: string[];
  /** The labels of the other fields that change. */
  other: string[];
  fields: FieldView[];
}

export const emptyComparison = (): Comparison => ({
  back: [],
  gone: [],
  changed: [],
  other: [],
  fields: [],
});

/** Equal values, with no regard to the order of object keys. */
export function same(a: unknown, b: unknown): boolean {
  return stable(a) === stable(b);
}

function stable(value: unknown): string {
  return JSON.stringify(value ?? null, (_key, v: unknown) =>
    v !== null && typeof v === "object" && !Array.isArray(v)
      ? Object.fromEntries(
          Object.entries(v as Record<string, unknown>).sort(([a], [b]) =>
            a < b ? -1 : 1,
          ),
        )
      : v,
  );
}

export const isRecord = (v: unknown): v is Record<string, unknown> =>
  v !== null && typeof v === "object" && !Array.isArray(v);

/** The items of `next` that `old` does not have, and the other way round. A
 * value that is no list counts as an empty list. */
export function listChange(
  old: unknown,
  next: unknown,
): { added: unknown[]; removed: unknown[] } {
  const a: unknown[] = Array.isArray(old) ? old : [];
  const b: unknown[] = Array.isArray(next) ? next : [];
  const before = new Set(a.map(stable));
  const after = new Set(b.map(stable));
  return {
    added: b.filter((v) => !before.has(stable(v))),
    removed: a.filter((v) => !after.has(stable(v))),
  };
}

/** One list item in words. A skill reference has its name and version. */
export function itemText(item: unknown): string {
  if (typeof item === "string") return nameText(item);
  if (isRecord(item) && typeof item.name === "string") {
    const version =
      typeof item.version === "number" ? ` v${String(item.version)}` : "";
    const off = item.enabled === false ? ` (${HISTORY_TEXT.off})` : "";
    return `${nameText(item.name)}${version}${off}`;
  }
  return nameText(JSON.stringify(item));
}
