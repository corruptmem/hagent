/**
 * The comparison of two definitions (TASK-293.6), from the field changes of
 * `GET api/agents/{id}/diff`.
 *
 * A field is a permission unless `PLAIN` names it. So a new field of the app
 * counts as a permission until a person decides that it is none.
 */
import type { FieldChange } from "../api/types";
import { formatDate } from "../components/dateTime";
import { nameText } from "../components/plainText";
import {
  DEFINITION_FIELDS,
  HISTORY_LABELS,
  HISTORY_TEXT,
  MACHINE_REPO_TEXT,
  PERMISSION_TEXT as P,
} from "../help";
import {
  emptyComparison,
  isRecord,
  itemText,
  listChange,
  same,
  type Comparison,
  type FieldView,
} from "./comparison";

/** The names of the things that a definition holds by ID. */
export interface Names {
  agent: (id: string) => string;
  target: (
    kind: "devices" | "areas" | "floors" | "labels",
    id: string,
  ) => string;
}

/** The fields that give the agent no right and no money. */
const PLAIN =
  /^(name|kind|instructions|operator_instructions|skills|result|concurrency|on_failure|machine\.template)(\.|$)/;

const EFFORTS = ["minimal", "low", "medium", "high"];

/** The limits with no value: what that means. */
const NO_VALUE: Record<string, string> = {
  "guardrails.max_ha_changes": HISTORY_TEXT.noLimit,
  "budget.daily_usd": HISTORY_TEXT.settingsDefault,
  "machine.limits.memory_mib": HISTORY_TEXT.machineSettings,
  "machine.limits.cpus": HISTORY_TEXT.machineSettings,
  "machine.limits.disk_gib": HISTORY_TEXT.machineSettings,
  "machine.limits.processes": HISTORY_TEXT.machineSettings,
};

/** A limit where no value means no limit at all. */
const OPEN = new Set(["guardrails.max_ha_changes"]);

const own = <T>(table: Record<string, T>, key: string): T | undefined =>
  Object.hasOwn(table, key) ? table[key] : undefined;

const REPO = /^machine\.repos\.([^.]+)\.remote(?:\.(.+))?$/;

const WAY = /^machine\.repos\.([^.]+)\.way$/;

export function fieldLabel(path: string): string {
  const way = WAY.exec(path);
  if (way) return P.repoField(nameText(way[1] ?? ""), MACHINE_REPO_TEXT.way);
  const repo = REPO.exec(path);
  if (repo) return P.repoField(nameText(repo[1] ?? ""), repo[2] ?? "remote");
  const parts = path.split(".");
  for (let n = parts.length; n > 0; n -= 1) {
    const prefix = parts.slice(0, n).join(".");
    const label =
      own(HISTORY_LABELS, prefix) ?? own(DEFINITION_FIELDS, prefix)?.label;
    // A part of a longer field keeps its own name.
    if (label)
      return n === parts.length
        ? label.replace(" (JSON)", "")
        : `${label}: ${nameText(parts.slice(n).join("."))}`;
  }
  return nameText(path);
}

/** The text of a value, or null when the value needs more than a line. */
export function valueText(path: string, value: unknown): string | null {
  if (value === null || value === undefined)
    return own(NO_VALUE, path) ?? HISTORY_TEXT.none;
  if (typeof value === "boolean")
    return value ? HISTORY_TEXT.on : HISTORY_TEXT.off;
  if (typeof value === "number") return String(value);
  if (typeof value === "string")
    return value.length > 80 || value.includes("\n") ? null : nameText(value);
  if (Array.isArray(value) && !value.length) return HISTORY_TEXT.none;
  return null;
}

type Effect = Pick<Comparison, "back" | "gone" | "changed">;

/** A list where each item gives a right. */
function grants(
  out: Effect,
  old: unknown,
  next: unknown,
  text: (item: string) => string,
  name: (item: string) => string = (item) => item,
): void {
  const { added, removed } = listChange(old, next);
  out.back.push(...added.map((v) => text(name(itemText(v)))));
  out.gone.push(...removed.map((v) => text(name(itemText(v)))));
}

/** A switch that gives a right when it is on. */
function gate(out: Effect, old: unknown, next: unknown, text: string): void {
  if (next === true && old !== true) out.back.push(text);
  if (old === true && next !== true) out.gone.push(text);
}

const SWITCHES: Record<string, string> = {
  "tools.ha.admin": P.admin,
  "tools.ha.services.any": P.anyService,
  "tools.ha.automations.view": P.viewAutomations,
  "tools.ha.automations.run.all": P.runAll,
  "tools.ha.automations.propose": P.propose,
  "tools.ha.automations.change": P.changeAutomations,
  "tools.self": P.self,
  "tools.peer": P.peer,
  "tools.radio": P.radio,
  "tools.notes": P.notes,
  "tools.config_files": P.configFiles,
  "assist.enabled": P.assist,
  "machine.notify_critical": P.critical,
  "machine.egress_standard": P.standardHosts,
};

type Kind = keyof typeof P.targets;

const isKind = (v: string): v is Kind => Object.hasOwn(P.targets, v);

const SCOPE = /^tools\.ha\.(read|control)\.(except\.)?([a-z]+)$/;
const INPUT = /^inputs\.(entities|devices)$/;

function effect(
  { path, old, new: next }: FieldChange,
  names: Names,
  out: Effect,
): boolean {
  const target = (kind: Kind) => (id: string) =>
    kind === "entities" || kind === "domains" ? id : names.target(kind, id);

  const toggle = own(SWITCHES, path);
  if (toggle) {
    gate(out, old, next, toggle);
    return true;
  }
  const scope = SCOPE.exec(path);
  if (scope) {
    const access = P.access[scope[1] === "read" ? "read" : "control"];
    const word = scope[3] ?? "";
    if (word === "all") {
      gate(out, old, next, P.all(access));
      return true;
    }
    if (!isKind(word)) return false;
    const name = target(word);
    if (!scope[2]) {
      grants(out, old, next, (v) => P.target(access, P.targets[word], v), name);
      return true;
    }
    // An exception takes a right: it counts the other way round.
    const { added, removed } = listChange(old, next);
    out.back.push(
      ...removed.map((v) =>
        P.exceptionGone(access, P.targets[word], name(itemText(v))),
      ),
    );
    out.gone.push(
      ...added.map((v) =>
        P.exceptionNew(access, P.targets[word], name(itemText(v))),
      ),
    );
    return true;
  }
  const input = INPUT.exec(path);
  if (input) {
    const word = input[1] === "devices" ? "devices" : "entities";
    grants(out, old, next, (v) => P.input(P.targets[word], v), target(word));
    return true;
  }
  switch (path) {
    case "tools.ha.services.allow":
      grants(out, old, next, P.service);
      return true;
    case "tools.ha.automations.run.entities":
      grants(out, old, next, P.run);
      return true;
    case "machine.provider_tools":
      grants(out, old, next, P.providerTool);
      return true;
    case "peers.send_to":
      grants(out, old, next, P.sendTo, names.agent);
      return true;
    case "peers.accept_from":
      grants(out, old, next, P.acceptFrom, names.agent);
      return true;
    case "guardrails.output_keys":
      outputs(out, old, next, P.outputKey, P.anyOutputKey);
      return true;
    case "guardrails.output_platforms":
      outputs(out, old, next, P.platform, P.anyPlatform);
      return true;
    case "machine.effort_caps":
      efforts(out, old, next);
      return true;
  }
  const repo = REPO.exec(path);
  if (repo) {
    const name = nameText(repo[1] ?? "");
    if (repo[2] === "url") {
      if (typeof next === "string") out.back.push(P.remote(name, next));
      if (typeof old === "string") out.gone.push(P.remote(name, old));
      return true;
    }
    if (repo[2] === "push") {
      gate(out, old, next, P.push(name));
      return true;
    }
    if (repo[2] === "allow_public") {
      gate(out, old, next, P.publicPush(name));
      return true;
    }
  }
  if (WAY.test(path)) {
    // The app leaves the default out.
    const text = (v: unknown) =>
      v === "origin" ? MACHINE_REPO_TEXT.origin : MACHINE_REPO_TEXT.copy;
    out.changed.push(P.moved(fieldLabel(path), text(old), text(next)));
    return true;
  }
  return limit(out, path, old, next);
}

/** An allowlist of outputs: empty permits each one. */
function outputs(
  out: Effect,
  old: unknown,
  next: unknown,
  text: (item: string) => string,
  any: string,
): void {
  const open = (v: unknown) => !Array.isArray(v) || v.length === 0;
  if (open(next) && !open(old)) out.back.push(any);
  else if (open(old) && !open(next)) out.gone.push(any);
  else grants(out, old, next, text);
}

function efforts(out: Effect, old: unknown, next: unknown): void {
  const a = isRecord(old) ? old : {};
  const b = isRecord(next) ? next : {};
  for (const model of new Set([...Object.keys(a), ...Object.keys(b)])) {
    const from = typeof a[model] === "string" ? a[model] : null;
    const to = typeof b[model] === "string" ? b[model] : null;
    if (from === to) continue;
    const name = nameText(model);
    if (to === null) out.back.push(P.noEffortCap(name, from ?? ""));
    else {
      const up = from !== null && EFFORTS.indexOf(to) > EFFORTS.indexOf(from);
      (up ? out.back : out.gone).push(
        P.effortCap(name, from ?? HISTORY_TEXT.noLimit, to),
      );
    }
  }
}

/** A number that limits the agent: a larger one gives more. */
function limit(
  out: Effect,
  path: string,
  old: unknown,
  next: unknown,
): boolean {
  const number = (v: unknown) => typeof v === "number" || v == null;
  if (!number(old) || !number(next) || (old == null && next == null))
    return false;
  const text = P.moved(
    fieldLabel(path),
    valueText(path, old) ?? "",
    valueText(path, next) ?? "",
  );
  if (typeof old === "number" && typeof next === "number")
    (next > old ? out.back : out.gone).push(text);
  else if (OPEN.has(path)) (next == null ? out.back : out.gone).push(text);
  else out.changed.push(text);
  return true;
}

function view(change: FieldChange, names: Names): FieldView {
  const { path, old, new: next } = change;
  const base = {
    path,
    label: fieldLabel(path),
    permission: !PLAIN.test(path),
  };
  if (!Array.isArray(old) && !Array.isArray(next))
    return { ...base, from: old, to: next };
  const { added, removed } = listChange(old, next);
  const word = path.split(".").at(-1) ?? "";
  const text = (item: unknown) => {
    const id = itemText(item);
    if (path.startsWith("peers.")) return names.agent(id);
    return word === "devices" ||
      word === "areas" ||
      word === "floors" ||
      word === "labels"
      ? names.target(word, id)
      : id;
  };
  return { ...base, added: added.map(text), removed: removed.map(text) };
}

// The hosts of the allowlist and their end times (TASK-293.16) give one right
// together: a host stays open until its end, or for ever without one.
const HOSTS = "machine.egress";
const ENDS = "machine.egress_ends";

const ofHosts = (path: string) =>
  path === HOSTS || path === ENDS || path.startsWith(`${ENDS}.`);

/** The end of each host on one side. The app gives the map as one value, or one
 * path for each host. */
function endMap(
  changes: readonly FieldChange[],
  side: "old" | "new",
): Map<string, string> {
  const found = new Map<string, string>();
  for (const change of changes) {
    if (change.path === HOSTS) continue;
    const value = change[side];
    const entries: [string, unknown][] =
      change.path === ENDS
        ? Object.entries(isRecord(value) ? value : {})
        : [[change.path.slice(ENDS.length + 1), value]];
    for (const [host, end] of entries)
      if (typeof end === "string") found.set(host, end);
  }
  return found;
}

const when = (time: string) =>
  Number.isNaN(Date.parse(time)) ? nameText(time) : formatDate(time);

function hostChanges(
  out: Comparison,
  changes: readonly FieldChange[],
  names: Names,
  now: number,
): void {
  const list = changes.find((c) => c.path === HOSTS);
  const { added, removed } = listChange(list?.old, list?.new);
  const came = new Set(added.map(String));
  const went = new Set(removed.map(String));
  const from = endMap(changes, "old");
  const to = endMap(changes, "new");
  // Until when a host is open, from now on.
  const until = (on: boolean, end: string | undefined) => {
    if (!on) return now;
    return end === undefined ? Infinity : Math.max(Date.parse(end), now);
  };

  if (list && !same(list.old, list.new)) out.fields.push(view(list, names));
  const lines = { added: [] as string[], removed: [] as string[] };
  const count = () => out.back.length + out.gone.length + out.changed.length;
  const start = count();
  const ended = [...from.keys(), ...to.keys()].sort();
  for (const host of new Set([...came, ...went, ...ended])) {
    const wasOn = !came.has(host);
    const isOn = !went.has(host);
    const a = from.get(host);
    const b = to.get(host);
    if (wasOn && isOn && a === b) continue;
    const name = nameText(host);
    const line = (end: string | undefined) =>
      end === undefined ? P.noEnd(name) : P.ends(name, when(end));
    if (a !== b) {
      if (wasOn) lines.removed.push(line(a));
      if (isOn) lines.added.push(line(b));
    }
    const before = until(wasOn, a);
    const after = until(isOn, b);
    if (after > before) {
      if (after !== Infinity) out.back.push(P.hostUntil(name, when(b ?? "")));
      else out.back.push(wasOn ? P.hostNoEnd(name) : P.host(name));
    } else if (after < before) {
      out.gone.push(
        after === now ? P.host(name) : P.hostAfter(name, when(b ?? "")),
      );
    } else out.changed.push(P.hostEnd(name));
  }
  if (lines.added.length || lines.removed.length)
    out.fields.push({
      path: ENDS,
      label: fieldLabel(ENDS),
      permission: true,
      ...lines,
    });
  // A change of the order only still shows.
  if (count() === start && list && !same(list.old, list.new))
    out.changed.push(fieldLabel(HOSTS));
}

export function compareDefinitions(
  changes: readonly FieldChange[],
  names: Names,
  now = Date.now(),
): Comparison {
  const out = emptyComparison();
  const hosts = changes.filter((c) => ofHosts(c.path));
  for (const change of changes) {
    // All host changes count together, at the place of the first one.
    if (change === hosts[0]) hostChanges(out, hosts, names, now);
    if (ofHosts(change.path) || same(change.old, change.new)) continue;
    const field = view(change, names);
    out.fields.push(field);
    if (!field.permission) {
      out.other.push(field.label);
      continue;
    }
    const before = out.back.length + out.gone.length + out.changed.length;
    const known = effect(change, names, out);
    // A field that no rule reads, or a change of the order only, still shows.
    if (
      known &&
      out.back.length + out.gone.length + out.changed.length > before
    )
      continue;
    if (typeof change.new === "boolean" || typeof change.old === "boolean")
      gate(out, change.old, change.new, field.label);
    else
      out.changed.push(
        P.moved(
          field.label,
          valueText(change.path, change.old) ?? "…",
          valueText(change.path, change.new) ?? "…",
        ),
      );
  }
  return out;
}
