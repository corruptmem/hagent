/**
 * The comparison of two states of the settings (TASK-293.6). A state holds the
 * stored value of each setting by its name. No value means the default.
 *
 * The state holds no API key: the history records only whether the settings
 * held one.
 */
import { humanise } from "../components/readableText";
import { nameText } from "../components/plainText";
import { HISTORY_TEXT, PERMISSION_TEXT as P, SETTINGS_FIELDS } from "../help";
import {
  emptyComparison,
  isRecord,
  itemText,
  listChange,
  same,
  type Comparison,
} from "./comparison";

export type SettingsState = Record<string, unknown>;

/** The harness setting name, without its kind. */
const bare = (name: string) => name.slice(name.indexOf(".") + 1);

const own = <T>(table: Record<string, T>, key: string): T | undefined =>
  Object.hasOwn(table, key) ? table[key] : undefined;

export function settingLabel(name: string): string {
  if (name.startsWith("api_key."))
    return HISTORY_TEXT.keyName(nameText(name.slice("api_key.".length)));
  const field = own(SETTINGS_FIELDS, bare(name));
  const named = field as { label?: string; name?: string } | undefined;
  return named?.label || named?.name || humanise(bare(name));
}

function partLabel(name: string, part: string): string {
  const field = own(SETTINGS_FIELDS, `${bare(name)}.${part}`) as
    { label?: string; name?: string } | undefined;
  return (
    field?.label || field?.name || `${settingLabel(name)}: ${nameText(part)}`
  );
}

const plain = (value: unknown): string | null => {
  if (value === null || value === undefined) return HISTORY_TEXT.none;
  if (typeof value === "boolean")
    return value ? HISTORY_TEXT.on : HISTORY_TEXT.off;
  if (typeof value === "number") return String(value);
  if (typeof value === "string")
    return value ? nameText(value) : HISTORY_TEXT.none;
  if (Array.isArray(value))
    return value.length ? value.map(itemText).join(", ") : HISTORY_TEXT.none;
  return null;
};

/** A stored value in words: no value shows the default. */
function said(stored: unknown, fallback: unknown): string | null {
  if (stored !== null && stored !== undefined) return plain(stored);
  const text = plain(fallback);
  return text === null ? null : HISTORY_TEXT.default(text);
}

/** The settings that limit what the agents do or spend. */
const BUDGETS = new Set(["daily_budget_usd", "agent_daily_budget_usd"]);
const PERMISSIONS = new Set([
  ...BUDGETS,
  "allowed_models",
  "egress_refused_networks",
  "egress_standard_hosts",
  "default_image",
]);

export function compareSettings(
  from: SettingsState,
  to: SettingsState,
  defaults: SettingsState,
): Comparison {
  const out = emptyComparison();
  const names = [...new Set([...Object.keys(from), ...Object.keys(to)])].sort();
  for (const name of names) {
    const old = from[name] ?? null;
    const next = to[name] ?? null;
    if (same(old, next)) continue;
    const fallback = defaults[name] ?? null;
    const label = settingLabel(name);
    const permission = PERMISSIONS.has(bare(name));
    const a = old ?? fallback;
    const b = next ?? fallback;

    if (Array.isArray(a) || Array.isArray(b)) {
      const { added, removed } = listChange(a, b);
      out.fields.push({
        path: name,
        label,
        permission,
        added: added.map(itemText),
        removed: removed.map(itemText),
      });
      if (bare(name) === "allowed_models") {
        out.back.push(...added.map((v) => P.models(itemText(v))));
        out.gone.push(...removed.map((v) => P.models(itemText(v))));
      } else if (bare(name) === "egress_standard_hosts") {
        out.back.push(...added.map((v) => P.standardHost(itemText(v))));
        out.gone.push(...removed.map((v) => P.standardHost(itemText(v))));
      } else if (bare(name) === "egress_refused_networks") {
        // A network that is refused no more is open again.
        out.back.push(...removed.map((v) => P.network(itemText(v))));
        out.gone.push(...added.map((v) => P.network(itemText(v))));
      } else out.other.push(label);
      continue;
    }

    if (isRecord(a) || isRecord(b)) {
      const one = isRecord(old) ? old : {};
      const two = isRecord(next) ? next : {};
      for (const part of new Set([...Object.keys(one), ...Object.keys(two)])) {
        if (same(one[part], two[part])) continue;
        const partName = partLabel(name, part);
        out.fields.push({
          path: `${name}.${part}`,
          label: partName,
          permission: false,
          from: one[part] ?? null,
          to: two[part] ?? null,
        });
        out.other.push(partName);
      }
      continue;
    }

    const texts = [said(old, fallback), said(next, fallback)] as const;
    out.fields.push({
      path: name,
      label,
      permission,
      from: texts[0],
      to: texts[1],
    });
    if (!permission) {
      out.other.push(label);
      continue;
    }
    const line = P.moved(label, texts[0] ?? "", texts[1] ?? "");
    if (
      BUDGETS.has(bare(name)) &&
      typeof a === "number" &&
      typeof b === "number"
    )
      (b >= a ? out.back : out.gone).push(line);
    else out.changed.push(line);
  }
  return out;
}
