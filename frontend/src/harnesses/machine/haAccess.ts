/**
 * The HA rows of the /permissions panel (TASK-210.28) and their changes.
 *
 * The definition has one level for the agent (`tools.ha.level`), a scope,
 * a services list, the inputs and the outputs. The access of an entity
 * follows `agent_scope` (`app/src/hagent_app/tools/scope.py`):
 *
 * - Control: the level `control` and a target of the scope that holds the
 *   entity (the entity, its domain, a device, area, floor or label, or
 *   `all`). Each service must also pass the services list. An output has
 *   Control at each level, with no services list.
 * - Read: the level `read` or `control`, and the scope, an input or an
 *   output holds the entity.
 * - The level `admin` gives each entity. The panel changes nothing then.
 *
 * The rule of the panel: a change gives or takes access only for the row
 * that the operator changed. When a change cannot keep to that rule, the
 * function throws `AccessError` with the reason and changes nothing.
 * `tools.ha.services` never changes here: a change that needs a new level
 * with a services list is refused. The app checks the saved definition
 * again (`PUT api/agents/{id}`).
 */
import type { AgentDefinition, Catalog, HaScope } from "../../api/types";

export type Access = "read" | "control";
export type TargetKind = keyof Omit<HaScope, "all"> | "all";
type GroupKind = "devices" | "areas" | "floors" | "labels";

/** The entities of a device, area, floor or label. */
export interface Registry {
  members: (kind: GroupKind, id: string) => ReadonlySet<string>;
}

/**
 * The registry from the HA catalogue. A label holds the entities, the
 * devices and the areas with the label, as in the app. The catalogue has no
 * hidden flag and no entity category, so a group can hold more entities here
 * than in the app. More members give more refusals, never more access. The
 * app check stays the final check.
 */
export function registryOf(catalog: Catalog | undefined): Registry | null {
  if (!catalog) return null;
  const devices = new Map(catalog.devices.map((d) => [d.id, d]));
  const floorOf = new Map(catalog.areas.map((a) => [a.id, a.floor_id]));
  const areaLabels = new Map(catalog.areas.map((a) => [a.id, a.labels ?? []]));
  const sets = new Map<string, Set<string>>();
  const add = (key: string, entity: string) => {
    const set = sets.get(key) ?? new Set<string>();
    set.add(entity);
    sets.set(key, set);
  };
  for (const e of catalog.entities) {
    const device = e.device_id === null ? undefined : devices.get(e.device_id);
    if (e.device_id !== null) add(`devices ${e.device_id}`, e.entity_id);
    const area = e.area_id ?? device?.area_id ?? null;
    if (area !== null) {
      add(`areas ${area}`, e.entity_id);
      const floor = floorOf.get(area);
      if (floor) add(`floors ${floor}`, e.entity_id);
    }
    const labels = [
      ...e.labels,
      ...(device?.labels ?? []),
      ...(area === null ? [] : (areaLabels.get(area) ?? [])),
    ];
    for (const l of labels) add(`labels ${l}`, e.entity_id);
  }
  const none = new Set<string>();
  return { members: (kind, id) => sets.get(`${kind} ${id}`) ?? none };
}

/** Where an access comes from. */
export interface Source {
  kind: TargetKind | "output" | "input";
  name: string;
}

/** One row of the panel with its real access. */
export interface HaRow {
  kind: TargetKind;
  /** The entity ID, the domain or the ID of a device, area, floor or label.
   * Empty for `all`. */
  name: string;
  access: Access;
  /** The source of the Control of the row when the row has no Control of
   * its own: an output or a scope target that holds it. */
  via: Source | null;
  /** The services list that limits the Control of the row. Empty: no
   * limit. */
  limit: string[];
  /** True when the scope or the inputs hold the row itself. False for an
   * output with no other entry. */
  own: boolean;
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
const GROUPS = ["devices", "areas", "floors", "labels"] as const;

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

function domainOf(entity: string): string {
  return entity.split(".", 1)[0] ?? "";
}

const GROUP_LABEL: Record<GroupKind, string> = {
  devices: "device",
  areas: "area",
  floors: "floor",
  labels: "label",
};

/** The source in words, for a row and for a refusal. */
export function sourceText(s: Source): string {
  if (s.kind === "output") return "output";
  if (s.kind === "all") return "all entities";
  if (s.kind === "input") return `input ${s.name}`;
  if (s.kind === "entities" || s.kind === "domains") return s.name;
  return `${GROUP_LABEL[s.kind]} ${s.name}`;
}

function listText(sources: readonly Source[]): string {
  return sources.map(sourceText).join(", ");
}

/** What the operator can do about the sources. The panel cannot remove an
 * output: the field `outputs` of the definition holds it. */
function nextStep(sources: readonly Source[]): string {
  return sources.some((s) => s.kind === "output")
    ? "The field outputs of the definition holds the output, not this panel. Change it there first."
    : "Remove that first.";
}

/** True when the rows need the members of a device, area, floor or label:
 * the scope or the inputs name one. Without the HA catalogue, such a
 * definition shows too little access. */
export function needsRegistry(definition: AgentDefinition): boolean {
  const { scope } = definition.tools.ha;
  return (
    GROUPS.some((k) => scope[k].length > 0) ||
    definition.inputs.devices.length > 0
  );
}

interface Sources {
  control: Source[];
  read: Source[];
}

/** The sources of the Control and of the Read of one entity. */
export function entitySources(
  definition: AgentDefinition,
  entity: string,
  reg: Registry | null,
): Sources {
  const { level, scope } = definition.tools.ha;
  if (level === "admin") {
    const all: Source[] = [{ kind: "all", name: "" }];
    return { control: all, read: all };
  }
  const output = definition.outputs.includes(entity);
  const control: Source[] = output ? [{ kind: "output", name: entity }] : [];
  if (level === "none") return { control, read: [] };
  const base: Source[] = [];
  if (scope.all) base.push({ kind: "all", name: "" });
  if (scope.entities.includes(entity))
    base.push({ kind: "entities", name: entity });
  const domain = domainOf(entity);
  if (scope.domains.includes(domain))
    base.push({ kind: "domains", name: domain });
  for (const kind of GROUPS) {
    for (const id of scope[kind]) {
      if (reg?.members(kind, id).has(entity)) base.push({ kind, name: id });
    }
  }
  if (level === "control") control.push(...base);
  const read = [...base];
  if (output) read.push({ kind: "output", name: entity });
  if (definition.inputs.entities.includes(entity))
    read.push({ kind: "input", name: entity });
  for (const id of definition.inputs.devices) {
    if (reg?.members("devices", id).has(entity))
      read.push({ kind: "input", name: `device ${id}` });
  }
  return { control, read };
}

/** The sources of a domain: only `all` and the domain itself hold it. */
function domainSources(definition: AgentDefinition, name: string): Sources {
  const { level, scope } = definition.tools.ha;
  const read: Source[] = [];
  if (level === "admin") read.push({ kind: "all", name: "" });
  if (level === "read" || level === "control") {
    if (scope.all) read.push({ kind: "all", name: "" });
    if (scope.domains.includes(name)) read.push({ kind: "domains", name });
  }
  return {
    control: level === "control" || level === "admin" ? read : [],
    read,
  };
}

function sourcesOf(
  definition: AgentDefinition,
  kind: "entities" | "domains",
  name: string,
  reg: Registry | null,
): Sources {
  return kind === "entities"
    ? entitySources(definition, name, reg)
    : domainSources(definition, name);
}

function ownEntry(definition: AgentDefinition, entity: string): boolean {
  return (
    definition.tools.ha.scope.entities.includes(entity) ||
    definition.inputs.entities.includes(entity)
  );
}

function entityRow(
  definition: AgentDefinition,
  name: string,
  reg: Registry | null,
): HaRow | null {
  const { control, read } = entitySources(definition, name, reg);
  const own = ownEntry(definition, name);
  if (control.length) {
    const self = control.some((s) => s.kind === "entities" && s.name === name);
    const output = control.some((s) => s.kind === "output");
    return {
      kind: "entities",
      name,
      access: "control",
      via: self
        ? null
        : (control.find((s) => s.kind !== "output") ?? control[0] ?? null),
      // The outputs path has no services list.
      limit: output ? [] : [...definition.tools.ha.services],
      own,
    };
  }
  if (!read.length) return null;
  return { kind: "entities", name, access: "read", via: null, limit: [], own };
}

/** The rows: the scope first, then the inputs, then the outputs. */
export function haRows(
  definition: AgentDefinition,
  reg: Registry | null = null,
): HaRow[] {
  const { level, scope, services } = definition.tools.ha;
  if (level === "admin") {
    const all: HaRow = {
      kind: "all",
      name: "",
      access: "control",
      via: null,
      limit: [],
      own: true,
    };
    return [all];
  }
  const rows: HaRow[] = [];
  const seen = new Set<string>();
  const push = (row: HaRow | null) => {
    if (row === null || seen.has(`${row.kind} ${row.name}`)) return;
    seen.add(`${row.kind} ${row.name}`);
    rows.push(row);
  };
  const control = level === "control";
  const target = (kind: TargetKind, name: string): HaRow => ({
    kind,
    name,
    access: control ? "control" : "read",
    via: null,
    limit: control ? [...services] : [],
    own: true,
  });
  if (level !== "none") {
    if (scope.all) push(target("all", ""));
    for (const kind of LISTS) {
      for (const name of scope[kind]) {
        push(
          kind === "entities"
            ? entityRow(definition, name, reg)
            : target(kind, name),
        );
      }
    }
    for (const name of definition.inputs.entities)
      push(entityRow(definition, name, reg));
    for (const name of definition.inputs.devices)
      push({ ...target("devices", name), access: "read", limit: [] });
  }
  for (const name of definition.outputs) push(entityRow(definition, name, reg));
  return rows;
}

/** True when the panel can switch the row between Read and Control. A row
 * with Control from another source has no switch: Read would change
 * nothing. */
export function canSwitch(definition: AgentDefinition, row: HaRow): boolean {
  if (definition.tools.ha.level === "admin") return false;
  if (row.via !== null || !row.own) return false;
  return row.kind === "entities" || row.kind === "domains";
}

/** True when the panel can add or remove rows, or remove this row. An
 * output that only the field `outputs` holds has no bin here. */
export function canRemove(definition: AgentDefinition, row?: HaRow): boolean {
  if (definition.tools.ha.level === "admin") return false;
  return row === undefined || row.own;
}

interface Parts {
  level: AgentDefinition["tools"]["ha"]["level"];
  scope: HaScope;
  inputs: { entities: string[]; devices: string[] };
}

function parts(definition: AgentDefinition): Parts {
  const { level, scope } = definition.tools.ha;
  return {
    level,
    scope: { ...EMPTY_SCOPE, ...scope },
    inputs: {
      entities: [...definition.inputs.entities],
      devices: [...definition.inputs.devices],
    },
  };
}

/**
 * The new definition. The services list never changes here. With another
 * level, the list would mean another thing: at `read` it names extra read
 * services, at `control` it limits the control services, and `none` takes
 * no list. So a change of the level fails when the list is not empty.
 */
function build(definition: AgentDefinition, p: Parts): AgentDefinition {
  const { level, services } = definition.tools.ha;
  if (p.level !== level && services.length) {
    throw new AccessError(
      `This change needs the level ${p.level}. The services list ` +
        `(${services.join(", ")}) would then mean another thing. ` +
        "Change the services in the definition first.",
    );
  }
  return {
    ...definition,
    tools: {
      ...definition.tools,
      ha: { level: p.level, scope: p.scope, services: [...services] },
    },
    inputs: { ...definition.inputs, ...p.inputs },
  };
}

/**
 * A level of `read` or `control` needs a target in the scope. With no target
 * left, the inputs become the scope at the level `read`. They had Read
 * before, and they keep it. With no input either, the level is `none`.
 */
function settle(p: Parts): Parts {
  if (p.level !== "read" && p.level !== "control") return p;
  if (hasTarget(p.scope)) return p;
  const { entities, devices } = p.inputs;
  if (entities.length || devices.length) {
    return {
      level: "read",
      scope: { ...EMPTY_SCOPE, entities, devices },
      inputs: { entities: [], devices: [] },
    };
  }
  return {
    level: "none",
    scope: EMPTY_SCOPE,
    inputs: { entities: [], devices: [] },
  };
}

/**
 * The first row at the level `none`. That level gives no Read, so the
 * inputs have no effect, and the panel says "The agent cannot read Home
 * Assistant". The new level would give the inputs Read, so they go.
 */
function fromNone(
  kind: "entities" | "domains",
  name: string,
  level: "read" | "control",
): Parts {
  return {
    level,
    scope: { ...EMPTY_SCOPE, [kind]: [name] },
    inputs: { entities: [], devices: [] },
  };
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
  return {
    level: "control",
    scope: { ...EMPTY_SCOPE, [kind]: [name] },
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

function onlyTarget(
  scope: HaScope,
  kind: "entities" | "domains",
  name: string,
): boolean {
  return (
    !scope.all &&
    LISTS.every((k) =>
      k === kind
        ? scope[k].length === 1 && scope[k][0] === name
        : scope[k].length === 0,
    )
  );
}

function checkLevel(definition: AgentDefinition) {
  if (definition.tools.ha.level === "admin") {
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
  reg: Registry | null = null,
): AgentDefinition {
  checkLevel(definition);
  const { kind, name } = row;
  if (kind !== "entities" && kind !== "domains") {
    throw new AccessError(
      `The panel cannot change the access of ${kind === "all" ? "all entities" : name}.`,
    );
  }
  const p = parts(definition);
  const src = sourcesOf(definition, kind, name, reg);
  const otherControl = src.control.filter(
    (s) => !(s.kind === kind && s.name === name),
  );
  if (access === "control") {
    if (src.control.length) return definition;
    if (p.level === "none")
      return build(definition, fromNone(kind, name, "control"));
    if (p.level === "read") return build(definition, rise(p, kind, name));
    p.scope = { ...p.scope, [kind]: withName(p.scope[kind], name) };
    p.inputs.entities = without(p.inputs.entities, name);
    return build(definition, p);
  }
  // Read.
  if (otherControl.length) {
    throw new AccessError(
      `${name} keeps Control through ${listText(otherControl)}, so Read ` +
        `here would change nothing. ${nextStep(otherControl)}`,
    );
  }
  if (!src.control.length && src.read.length) return definition;
  if (p.level === "none")
    return build(definition, fromNone(kind, name, "read"));
  if (p.level === "read") {
    p.scope = { ...p.scope, [kind]: withName(p.scope[kind], name) };
    return build(definition, p);
  }
  // The level control.
  if (p.scope[kind].includes(name) && onlyTarget(p.scope, kind, name)) {
    // The only target with Control: the level read keeps it as Read.
    return build(definition, { ...p, level: "read" });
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
  reg: Registry | null = null,
): AgentDefinition {
  checkLevel(definition);
  if (row.kind === "entities" && !ownEntry(definition, row.name)) {
    if (definition.outputs.includes(row.name)) {
      throw new AccessError(
        `${row.name} is an output of the agent. The field outputs of the ` +
          "definition holds it, not this panel.",
      );
    }
    return definition;
  }
  const p = parts(definition);
  if (row.kind === "all") {
    if (!p.scope.all) return definition;
    p.scope = { ...p.scope, all: false };
  } else {
    p.scope = { ...p.scope, [row.kind]: without(p.scope[row.kind], row.name) };
    if (row.kind === "entities" || row.kind === "devices") {
      p.inputs[row.kind] = without(p.inputs[row.kind], row.name);
    }
  }
  const next = build(definition, settle(p));
  if (row.kind === "entities") {
    const left = entitySources(next, row.name, reg);
    const stays = left.control.length ? left.control : left.read;
    if (stays.length) {
      throw new AccessError(
        `${row.name} keeps ${left.control.length ? "Control" : "Read"} ` +
          `through ${listText(stays)}. ${nextStep(stays)}`,
      );
    }
  }
  return JSON.stringify(next) === JSON.stringify(definition)
    ? definition
    : next;
}

/**
 * Give each entity Read or Control (`tools.ha.scope.all`, TASK-246). The
 * app refuses a scope with `all` and a list, so the lists go. `all` holds
 * each of their entities, so no entity loses access. The inputs stay: they
 * keep Read when the operator removes "All entities" later. At the level
 * `none` the inputs had no effect, so they go, as for the first row.
 *
 * Read at the level `control` would end the Control of each target of the
 * scope, so it fails. Control gives Control of each entity: that is the
 * choice of the operator.
 */
export function addAll(
  definition: AgentDefinition,
  access: Access,
): AgentDefinition {
  checkLevel(definition);
  const p = parts(definition);
  if (p.scope.all) {
    throw new AccessError(
      "The agent already has all entities. Use its row instead.",
    );
  }
  if (p.level === "none") {
    return build(definition, {
      level: access,
      scope: { ...EMPTY_SCOPE, all: true },
      inputs: { entities: [], devices: [] },
    });
  }
  if (access === "read" && p.level === "control") {
    throw new AccessError(
      "All entities with Read would end the Control of the other targets. " +
        "Add all entities with Control, or give the other targets Read first.",
    );
  }
  return build(definition, {
    ...p,
    level: access,
    scope: { ...EMPTY_SCOPE, all: true },
  });
}

/** The effect of a removal in words, when it cuts the HA access of the
 * agent: the row "All entities", or the last target, which takes the level
 * to `none`. Null for another removal. */
export function removalEffect(
  before: AgentDefinition,
  after: AgentDefinition,
  row: { kind: TargetKind },
): string | null {
  const outputs = after.outputs.length
    ? " Its outputs keep Control: the field outputs of the definition holds them."
    : "";
  if (before.tools.ha.level !== "none" && after.tools.ha.level === "none") {
    return (
      "The agent loses all Home Assistant access: it can read no entity " +
      `and call no service.${outputs}`
    );
  }
  if (row.kind === "all") {
    return (
      "The agent loses the access to all entities. It keeps only the " +
      `access of the other rows.${outputs}`
    );
  }
  return null;
}

/** Add an entity or a domain that the operator typed or picked. */
export function addTarget(
  definition: AgentDefinition,
  name: string,
  access: Access,
  reg: Registry | null = null,
): AgentDefinition {
  const kind = kindOf(name);
  if (kind === null) {
    throw new AccessError(
      `${name} is not an entity ID (light.hall) or a domain (light).`,
    );
  }
  checkLevel(definition);
  const src = sourcesOf(definition, kind, name, reg);
  const has = src.control.length ? src.control : src.read;
  if (has.length) {
    throw new AccessError(
      `The agent already has ${src.control.length ? "Control" : "Read"} of ` +
        `${name} through ${listText(has)}. Use its row instead.`,
    );
  }
  return setAccess(definition, { kind, name }, access, reg);
}
