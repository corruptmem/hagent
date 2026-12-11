/**
 * The HA rows of the /permissions panel (TASK-210.28) and their changes.
 *
 * The definition has one level for the agent (`tools.ha.level`) and a scope.
 * The panel shows one row for each target with Read or Control. This module
 * maps the rows to the definition in the same way as an approved harness
 * request (`app/src/hagent_app/machine/grants.py`):
 *
 * - At the level `control`, a target of `tools.ha.scope` has Control. An
 *   entity or a device of `inputs` has Read.
 * - At the level `read`, each target of the scope and of `inputs` has Read.
 * - At the level `admin`, the agent has each entity. The panel changes
 *   nothing then.
 *
 * Each change gives Control or Read only to the row that the operator
 * changed. When a change would give more, the function throws
 * `AccessError` and changes nothing. The app checks the saved definition
 * again (`PUT api/agents/{id}`).
 */
import type { AgentDefinition, HaScope } from "../../api/types";

export type Access = "read" | "control";
export type TargetKind = keyof Omit<HaScope, "all"> | "all";

/** One target of the HA scope with its access. */
export interface HaRow {
  kind: TargetKind;
  /** The entity ID, the domain or the ID of a device, area, floor or label.
   * Empty for `all`. */
  name: string;
  access: Access;
}

/** A change that the panel does not make. The text tells the operator why. */
export class AccessError extends Error {}

const LISTS = [
  "entities",
  "domains",
  "devices",
  "areas",
  "floors",
  "labels",
] as const;
type ListKind = (typeof LISTS)[number];

const ENTITY = /^[a-z0-9_]+\.[a-z0-9_]+$/;
const DOMAIN = /^[a-z0-9_]+$/;

/** The kind of a name that the operator typed: an entity or a domain. */
export function kindOf(name: string): "entities" | "domains" | null {
  if (ENTITY.test(name)) return "entities";
  if (DOMAIN.test(name)) return "domains";
  return null;
}

const EMPTY_SCOPE: HaScope = {
  all: false,
  entities: [],
  devices: [],
  areas: [],
  floors: [],
  labels: [],
  domains: [],
};

function hasTarget(scope: HaScope): boolean {
  return scope.all || LISTS.some((k) => scope[k].length > 0);
}

function without(list: readonly string[], name: string): string[] {
  return list.filter((n) => n !== name);
}

function withName(list: readonly string[], name: string): string[] {
  return list.includes(name) ? [...list] : [...list, name];
}

/** The rows: the scope first, then the inputs. */
export function haRows(definition: AgentDefinition): HaRow[] {
  const { level, scope } = definition.tools.ha;
  if (level === "none") return [];
  if (level === "admin") return [{ kind: "all", name: "", access: "control" }];
  const access: Access = level === "control" ? "control" : "read";
  const rows: HaRow[] = scope.all ? [{ kind: "all", name: "", access }] : [];
  for (const kind of LISTS) {
    for (const name of scope[kind]) rows.push({ kind, name, access });
  }
  const seen = new Set(rows.map((r) => `${r.kind} ${r.name}`));
  const { inputs } = definition;
  for (const [kind, names] of [
    ["entities", inputs.entities],
    ["devices", inputs.devices],
  ] as const) {
    for (const name of names) {
      if (!seen.has(`${kind} ${name}`))
        rows.push({ kind, name, access: "read" });
    }
  }
  return rows;
}

/** True when the panel can switch the row between Read and Control. */
export function canSwitch(definition: AgentDefinition, row: HaRow): boolean {
  if (definition.tools.ha.level === "admin") return false;
  return row.kind === "entities" || row.kind === "domains";
}

/** True when the panel can remove the row. */
export function canRemove(definition: AgentDefinition): boolean {
  return definition.tools.ha.level !== "admin";
}

interface Parts {
  level: AgentDefinition["tools"]["ha"]["level"];
  scope: HaScope;
  services: string[];
  inputs: { entities: string[]; devices: string[] };
}

function parts(definition: AgentDefinition): Parts {
  const { level, scope, services } = definition.tools.ha;
  return {
    level,
    scope: { ...EMPTY_SCOPE, ...scope },
    services: [...services],
    inputs: {
      entities: [...definition.inputs.entities],
      devices: [...definition.inputs.devices],
    },
  };
}

function build(definition: AgentDefinition, p: Parts): AgentDefinition {
  return {
    ...definition,
    tools: {
      ...definition.tools,
      ha: { level: p.level, scope: p.scope, services: p.services },
    },
    inputs: { ...definition.inputs, ...p.inputs },
  };
}

/**
 * A level of `read` or `control` needs a target in the scope. With no target
 * left, the inputs become the scope at the level `read`. They had Read
 * before, and they keep it. With no input either, the level is `none`.
 * The services list has another meaning at another level, so a change of
 * the level clears it. An empty list at `read` permits only the built-in
 * read services.
 */
function settle(p: Parts): Parts {
  if (p.level !== "read" && p.level !== "control") return p;
  if (hasTarget(p.scope)) return p;
  const { entities, devices } = p.inputs;
  if (entities.length || devices.length) {
    return {
      level: "read",
      scope: { ...EMPTY_SCOPE, entities, devices },
      services: [],
      inputs: { entities: [], devices: [] },
    };
  }
  return {
    level: "none",
    scope: EMPTY_SCOPE,
    services: [],
    inputs: { entities: [], devices: [] },
  };
}

function label(row: { kind: TargetKind; name: string }): string {
  return row.kind === "all" ? "all entities" : row.name;
}

/**
 * Give Control of one entity or domain at the level `read`. The level
 * `control` gives Control of each target of the scope. So each other entity
 * and device of the scope moves to the inputs first, where it keeps Read. A
 * domain, an area, a floor, a label or `all` cannot move there: the change
 * then fails.
 */
function rise(p: Parts, kind: "entities" | "domains", name: string): Parts {
  const others: string[] = [];
  if (p.scope.all) others.push("all entities");
  for (const k of ["domains", "areas", "floors", "labels"] as const) {
    for (const n of p.scope[k]) if (!(k === kind && n === name)) others.push(n);
  }
  if (others.length) {
    throw new AccessError(
      `Control of ${name} would also give Control of ${others.join(", ")}. ` +
        "Remove them first, or add their entities one by one.",
    );
  }
  const scope = { ...EMPTY_SCOPE, [kind]: [name] };
  return {
    level: "control",
    scope,
    // The read services of the level read are not control services.
    services: [],
    inputs: {
      entities: [
        ...p.inputs.entities,
        ...p.scope.entities.filter((e) => !(kind === "entities" && e === name)),
      ].filter((e, i, all) => all.indexOf(e) === i),
      devices: [...p.inputs.devices, ...p.scope.devices].filter(
        (e, i, all) => all.indexOf(e) === i,
      ),
    },
  };
}

function only(scope: HaScope, kind: ListKind, name: string): boolean {
  return (
    !scope.all &&
    LISTS.every((k) =>
      k === kind
        ? scope[k].length === 1 && scope[k][0] === name
        : scope[k].length === 0,
    )
  );
}

function checkLevel(p: Parts) {
  if (p.level === "admin") {
    throw new AccessError(
      "The agent has the level admin: it has each entity. Change the level first.",
    );
  }
}

/** Give one entity or domain Read or Control. */
export function setAccess(
  definition: AgentDefinition,
  row: { kind: TargetKind; name: string },
  access: Access,
): AgentDefinition {
  const p = parts(definition);
  checkLevel(p);
  const { kind, name } = row;
  if (kind !== "entities" && kind !== "domains") {
    throw new AccessError(
      `The panel cannot change the access of ${label(row)}.`,
    );
  }
  const inScope = p.scope[kind].includes(name);
  const inInputs = kind === "entities" && p.inputs.entities.includes(name);
  // `all` holds each entity: the scope must have no list then.
  if (p.scope.all && (access === "read" || p.level === "control")) {
    return definition;
  }
  if (access === "control") {
    if (p.level === "control") {
      if (inScope) return definition;
      p.scope = { ...p.scope, [kind]: withName(p.scope[kind], name) };
      p.inputs.entities = without(p.inputs.entities, name);
      return build(definition, p);
    }
    if (p.level === "none") {
      return build(definition, {
        level: "control",
        scope: { ...EMPTY_SCOPE, [kind]: [name] },
        services: [],
        inputs: p.inputs,
      });
    }
    // The level read.
    const risen = rise(p, kind, name);
    return build(definition, risen);
  }
  // Read.
  if (p.level !== "control") {
    if (inScope || inInputs) return definition;
    // The level none has no services list.
    if (p.level === "none") p.services = [];
    p.level = "read";
    p.scope = { ...p.scope, [kind]: withName(p.scope[kind], name) };
    return build(definition, p);
  }
  if (inInputs && !inScope) return definition;
  // The only target with Control: the level read keeps it as Read.
  if (only(p.scope, kind, name)) {
    return build(definition, { ...p, level: "read", services: [] });
  }
  if (kind === "domains") {
    throw new AccessError(
      `${name} can have Read only when no other target has Control. ` +
        "Add its entities one by one with Read instead.",
    );
  }
  p.scope = { ...p.scope, entities: without(p.scope.entities, name) };
  p.inputs.entities = withName(p.inputs.entities, name);
  return build(definition, settle(p));
}

/** Take one target away: from the scope and from the inputs. */
export function removeTarget(
  definition: AgentDefinition,
  row: { kind: TargetKind; name: string },
): AgentDefinition {
  const p = parts(definition);
  checkLevel(p);
  if (row.kind === "all") {
    if (!p.scope.all) return definition;
    p.scope = { ...p.scope, all: false };
  } else {
    p.scope = { ...p.scope, [row.kind]: without(p.scope[row.kind], row.name) };
    if (row.kind === "entities" || row.kind === "devices") {
      p.inputs[row.kind] = without(p.inputs[row.kind], row.name);
    }
  }
  const after = settle(p);
  const next = build(definition, after);
  return JSON.stringify(next) === JSON.stringify(definition)
    ? definition
    : next;
}

/** Add an entity or a domain that the operator typed or picked. */
export function addTarget(
  definition: AgentDefinition,
  name: string,
  access: Access,
): AgentDefinition {
  const kind = kindOf(name);
  if (kind === null) {
    throw new AccessError(
      `${name} is not an entity ID (light.hall) or a domain (light).`,
    );
  }
  return setAccess(definition, { kind, name }, access);
}
