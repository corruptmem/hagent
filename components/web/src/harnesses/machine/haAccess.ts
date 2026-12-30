/**
 * The HA rows of the /permissions panel (TASK-210.28).
 *
 * TASK-248.1 changed `tools.ha` of the definition: a `read` scope, a
 * `control` scope, `services` (`any` and `allow`) and `admin`. The field
 * `outputs` is gone: its entities are control entities now. The access of
 * an entity follows `agent_scope` (`components/hagentd/src/hagent_app/tools/scope.py`):
 *
 * - Control: a target of `control` holds the entity (the entity, its
 *   domain, a device, area, floor or label, or `all`). Each service must
 *   also pass `services`.
 * - Read: a target of `read` or of `control` holds the entity, or an input
 *   does, while the agent has at least one read or control target. Control
 *   implies read.
 * - `admin` gives each entity.
 *
 * Each edit maps a row directly to `read` or `control` (TASK-248.3): a
 * switch moves the name between scopes. A move to Read for a group
 * carries over the Control exceptions. The services are a separate part (`services.any` and
 * `services.allow`). Each change function throws `AccessError` with the
 * reason when it cannot make the change. The app checks each saved
 * definition (`PUT api/agents/{id}`).
 */
import type {
  AgentDefinition,
  Catalog,
  HaScope,
  HaExceptions,
  HaTools,
} from "../../api/types";

export type Access = "read" | "control";
export type TargetKind = keyof Omit<HaScope, "except">;
type GroupKind = "devices" | "areas" | "floors" | "labels";

/** The entities of a device, area, floor or label. */
export interface Registry {
  entities: string[];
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
  return {
    entities: catalog.entities.map((e) => e.entity_id),
    members: (kind, id) => sets.get(`${kind} ${id}`) ?? none,
  };
}

/** Where an access comes from. */
export interface Source {
  kind: TargetKind | "input";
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
   * its own: a control target that holds it. */
  via: Source | null;
  /** The services that limit the Control of the row. Empty: each service
   * that is not indirect (`any`). */
  limit: string[];
  /** True when a scope or the inputs hold the row itself. */
  own: boolean;
  blocked?: boolean;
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

function hasTarget(scope: HaScope): boolean {
  return scope.all || LISTS.some((k) => scope[k].length > 0);
}

/** True when the agent has a read or a control target: then its inputs
 * are readable too. */
function enabled(ha: HaTools): boolean {
  return hasTarget(ha.read) || hasTarget(ha.control);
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
  if (s.kind === "all") return "all entities";
  if (s.kind === "input") return `input ${s.name}`;
  if (s.kind === "entities" || s.kind === "domains") return s.name;
  return `${GROUP_LABEL[s.kind]} ${s.name}`;
}

/** True when the rows need the members of a device, area, floor or label:
 * a scope or the inputs name one. Without the HA catalogue, such a
 * definition shows too little access. */
export function needsRegistry(definition: AgentDefinition): boolean {
  const { read, control } = definition.tools.ha;
  return (
    GROUPS.some((k) => read[k].length > 0 || control[k].length > 0) ||
    [read, control].some(
      (scope) => scope.except?.devices?.length || scope.except?.labels?.length,
    ) ||
    definition.inputs.devices.length > 0
  );
}

interface Sources {
  control: Source[];
  read: Source[];
}

/** The targets of `scope` that hold `entity`. */
function holders(
  scope: HaScope,
  entity: string,
  reg: Registry | null,
): Source[] {
  const found: Source[] = [];
  if (scope.all) found.push({ kind: "all", name: "" });
  if (scope.entities.includes(entity))
    found.push({ kind: "entities", name: entity });
  const domain = domainOf(entity);
  if (scope.domains.includes(domain))
    found.push({ kind: "domains", name: domain });
  for (const kind of GROUPS) {
    for (const id of scope[kind]) {
      if (reg?.members(kind, id).has(entity)) found.push({ kind, name: id });
    }
  }
  return found;
}

function excluded(
  scope: HaScope,
  entity: string,
  reg: Registry | null,
): boolean {
  const rule = scope.except;
  if (!rule) return false;
  return Boolean(
    rule.entities?.includes(entity) ||
    rule.domains?.includes(domainOf(entity)) ||
    rule.devices?.some(
      (id) => !reg || reg.members("devices", id).has(entity),
    ) ||
    rule.labels?.some((id) => !reg || reg.members("labels", id).has(entity)),
  );
}

type Target = Pick<HaRow, "kind" | "name">;

function blocks(scope: HaScope, row: Target, reg: Registry | null): boolean {
  const { kind, name } = row;
  if (kind === "entities") return excluded(scope, name, reg);
  if (kind === "domains" || kind === "devices" || kind === "labels")
    return scope.except?.[kind]?.includes(name) ?? false;
  return false;
}

export const EXCEPTION_KINDS = [
  "entities",
  "domains",
  "devices",
  "labels",
] as const;

function combinedExceptions(
  read: HaExceptions = {},
  control: HaExceptions = {},
): HaExceptions {
  const next = { ...read };
  for (const key of EXCEPTION_KINDS) {
    const extra = control[key];
    if (extra?.length)
      next[key] = [...new Set([...(read[key] ?? []), ...extra])];
  }
  return next;
}

/** Known independent grants that the copied exceptions will remove. */
export function lostRead(
  definition: AgentDefinition,
  reg: Registry | null,
): string[] {
  const { read, control } = definition.tools.ha;
  const ids = new Set([
    ...read.entities,
    ...definition.inputs.entities,
    ...(control.except?.entities ?? []),
    ...(reg?.entities ?? []),
  ]);
  return [...ids].filter(
    (id) =>
      excluded(control, id, reg) &&
      entitySources(definition, id, reg).read.length > 0,
  );
}

/** Changing an exception affects every target of the scope. */
export function changeException(
  definition: AgentDefinition,
  access: Access,
  kind: keyof HaExceptions,
  name: string,
  remove: boolean,
): AgentDefinition {
  checkAdmin(definition);
  const ha = definition.tools.ha;
  const scope = { ...ha[access] };
  const { [kind]: current, ...other } = scope.except ?? {};
  const ids = current ?? [];
  const present = ids.includes(name);
  if (remove ? !present : present) return definition;
  const updated = remove ? without(ids, name) : [...ids, name];
  const rules = updated.length ? { ...other, [kind]: updated } : other;
  if (Object.keys(rules).length) scope.except = rules;
  else delete scope.except;
  return {
    ...definition,
    tools: { ...definition.tools, ha: { ...ha, [access]: scope } },
  };
}

/** The sources of the Control and of the Read of one entity. */
export function entitySources(
  definition: AgentDefinition,
  entity: string,
  reg: Registry | null,
): Sources {
  const ha = definition.tools.ha;
  if (ha.admin) {
    const all: Source[] = [{ kind: "all", name: "" }];
    return { control: all, read: all };
  }
  if (!enabled(ha) || excluded(ha.read, entity, reg))
    return { control: [], read: [] };
  const control = excluded(ha.control, entity, reg)
    ? []
    : holders(ha.control, entity, reg);
  const read = [...control, ...holders(ha.read, entity, reg)];
  if (definition.inputs.entities.includes(entity))
    read.push({ kind: "input", name: entity });
  for (const id of definition.inputs.devices) {
    if (reg?.members("devices", id).has(entity))
      read.push({ kind: "input", name: `device ${id}` });
  }
  return { control, read };
}

function ownEntry(definition: AgentDefinition, entity: string): boolean {
  const { read, control } = definition.tools.ha;
  return (
    read.entities.includes(entity) ||
    control.entities.includes(entity) ||
    definition.inputs.entities.includes(entity)
  );
}

function limitOf(ha: HaTools): string[] {
  return ha.services.any ? [] : [...ha.services.allow];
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
    return {
      kind: "entities",
      name,
      access: "control",
      via: self ? null : (control[0] ?? null),
      limit: limitOf(definition.tools.ha),
      own,
    };
  }
  if (!read.length) return null;
  return { kind: "entities", name, access: "read", via: null, limit: [], own };
}

/** The rows: the control scope first, then the read scope, then the
 * inputs. */
export function haRows(
  definition: AgentDefinition,
  reg: Registry | null = null,
): HaRow[] {
  const ha = definition.tools.ha;
  if (ha.admin) {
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
  if (!enabled(ha)) return [];
  const rows: HaRow[] = [];
  const seen = new Set<string>();
  const push = (row: HaRow) => {
    const id = `${row.kind} ${row.name}`;
    if (seen.has(id)) return;
    seen.add(id);
    if (row.kind === "entities") {
      rows.push(
        entityRow(definition, row.name, reg) ?? { ...row, blocked: true },
      );
    } else if (
      blocks(ha.read, row, reg) ||
      (row.access === "control" && blocks(ha.control, row, reg))
    ) {
      const independent = ownAccess(definition, row, reg).access === "read";
      rows.push(
        independent
          ? { ...row, access: "read", limit: [] }
          : { ...row, blocked: true },
      );
    } else rows.push(row);
  };
  const target = (kind: TargetKind, name: string, access: Access): HaRow => ({
    kind,
    name,
    access,
    via: null,
    limit: access === "control" ? limitOf(ha) : [],
    own: true,
  });
  for (const access of ["control", "read"] as const) {
    const scope = ha[access];
    if (scope.all) push(target("all", "", access));
    for (const kind of LISTS) {
      for (const name of scope[kind]) {
        push(target(kind, name, access));
      }
    }
  }
  for (const name of definition.inputs.entities)
    push(target("entities", name, "read"));
  for (const name of definition.inputs.devices)
    push(target("devices", name, "read"));
  return rows;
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

function without(list: readonly string[], name: string): string[] {
  return list.filter((n) => n !== name);
}

function withName(list: readonly string[], name: string): string[] {
  return list.includes(name) ? [...list] : [...list, name];
}

function listText(sources: readonly Source[]): string {
  return sources.map(sourceText).join(", ");
}

function copyScope(scope: HaScope): HaScope {
  return {
    all: scope.all,
    entities: [...scope.entities],
    devices: [...scope.devices],
    areas: [...scope.areas],
    floors: [...scope.floors],
    labels: [...scope.labels],
    domains: [...scope.domains],
  };
}

/** A copy of the HA part and of the inputs, for one change. */
interface Parts {
  read: HaScope;
  control: HaScope;
  services: { any: boolean; allow: string[] };
  inputs: { entities: string[]; devices: string[] };
}

function parts(definition: AgentDefinition): Parts {
  const ha = definition.tools.ha;
  return {
    read: copyScope(ha.read),
    control: copyScope(ha.control),
    services: { any: ha.services.any, allow: [...ha.services.allow] },
    inputs: {
      entities: [...definition.inputs.entities],
      devices: [...definition.inputs.devices],
    },
  };
}

/** The new definition, or the same object when nothing changed. */
function build(definition: AgentDefinition, p: Parts): AgentDefinition {
  const next: AgentDefinition = {
    ...definition,
    tools: {
      ...definition.tools,
      ha: {
        // The other rights stay, for example the ones on automations.
        ...definition.tools.ha,
        // Replacing a list with all or removing a target keeps its exceptions.
        read: { ...definition.tools.ha.read, ...p.read },
        control: { ...definition.tools.ha.control, ...p.control },
        services: p.services,
        admin: false,
      },
    },
    inputs: { ...definition.inputs, ...p.inputs },
  };
  const same =
    JSON.stringify(next.tools.ha) === JSON.stringify(definition.tools.ha) &&
    JSON.stringify(next.inputs) === JSON.stringify(definition.inputs);
  return same ? definition : next;
}

function checkAdmin(definition: AgentDefinition) {
  if (definition.tools.ha.admin) {
    throw new AccessError(
      "The agent has admin access: it has each entity and each service. " +
        "Change admin in the definition first.",
    );
  }
}

/**
 * The inputs give Read only while the agent has a read or a control
 * target. When a removal leaves no target, the inputs go into the read
 * scope too, so that they keep their Read. They also stay inputs. With no
 * input either, the services go: the app refuses services with no target,
 * and the agent has no HA access left.
 */
function settle(p: Parts): Parts {
  if (hasTarget(p.read) || hasTarget(p.control)) return p;
  const { entities, devices } = p.inputs;
  if (entities.length || devices.length) {
    return {
      ...p,
      read: { ...EMPTY_SCOPE, entities: [...entities], devices: [...devices] },
    };
  }
  return { ...p, services: { any: false, allow: [] } };
}

/** The access of a row's own name, from the scopes and the inputs. Null:
 * no access. */
function ownAccess(
  definition: AgentDefinition,
  row: { kind: TargetKind; name: string },
  reg: Registry | null,
): { access: Access | null; control: Source[] } {
  const ha = definition.tools.ha;
  if (row.kind === "entities") {
    const { control, read } = entitySources(definition, row.name, reg);
    if (control.length) return { access: "control", control };
    return { access: read.length ? "read" : null, control };
  }
  if (row.kind === "all") {
    if (ha.control.all)
      return { access: "control", control: [{ kind: "all", name: "" }] };
    return { access: ha.read.all ? "read" : null, control: [] };
  }
  const control: Source[] = [];
  if (blocks(ha.read, row, reg)) return { access: null, control };
  const blocked = blocks(ha.control, row, reg);
  if (!blocked && ha.control.all) control.push({ kind: "all", name: "" });
  if (!blocked && ha.control[row.kind].includes(row.name))
    control.push({ kind: row.kind, name: row.name });
  if (control.length) return { access: "control", control };
  const read =
    ha.read.all ||
    ha.read[row.kind].includes(row.name) ||
    (row.kind === "devices" && definition.inputs.devices.includes(row.name));
  // A read target gives the inputs no Read without a target.
  return { access: read && enabled(ha) ? "read" : null, control };
}

/** True when the panel can switch the row between Read and Control. A row
 * with Control from another source has no switch: Read would change
 * nothing. */
export function canSwitch(definition: AgentDefinition, row: HaRow): boolean {
  if (definition.tools.ha.admin) return false;
  return !row.blocked && row.via === null && row.own;
}

/** True when the panel can add or remove rows, or remove this row. */
export function canRemove(definition: AgentDefinition, row?: HaRow): boolean {
  if (definition.tools.ha.admin) return false;
  return row === undefined || row.own;
}

function checkException(
  definition: AgentDefinition,
  row: Target,
  access: Access,
  reg: Registry | null,
) {
  const ha = definition.tools.ha;
  if (
    blocks(ha.read, row, reg) ||
    (access === "control" && blocks(ha.control, row, reg))
  ) {
    throw new AccessError(`An exception blocks this access to ${row.name}.`);
  }
}

/**
 * Give one row Read or Control. Control puts the name into `control` and
 * takes it out of `read`: control implies read. Read puts it into `read`
 * and takes it out of `control`. A Read fails when another target keeps
 * the Control of the row. The inputs change only for the first target.
 */
export function setAccess(
  definition: AgentDefinition,
  row: { kind: TargetKind; name: string },
  access: Access,
  reg: Registry | null = null,
): AgentDefinition {
  checkAdmin(definition);
  checkException(definition, row, access, reg);
  const ha = definition.tools.ha;
  const now = ownAccess(definition, row, reg);
  if (now.access === access) return definition;
  const p = parts(definition);
  if (
    access === "read" &&
    now.access === "control" &&
    row.kind !== "entities" &&
    ha.control.except
  ) {
    p.read.except = combinedExceptions(ha.read.except, ha.control.except);
  }
  if (!enabled(definition.tools.ha)) {
    // The first target. With no target, the inputs give no Read, and the
    // panel says "The agent cannot read Home Assistant". The first target
    // would give them Read, so they go.
    p.inputs = { entities: [], devices: [] };
  }
  if (row.kind === "all") {
    if (access === "control") {
      p.control = { ...EMPTY_SCOPE, all: true };
      p.read = { ...p.read, all: false };
    } else {
      // Read of all entities holds each read target: the app refuses
      // `all` with a list.
      p.control = { ...p.control, all: false };
      p.read = { ...p.read, ...EMPTY_SCOPE, all: true };
    }
    return build(definition, p);
  }
  const kind = row.kind;
  if (access === "control") {
    p.control = { ...p.control, [kind]: withName(p.control[kind], row.name) };
    p.read = { ...p.read, [kind]: without(p.read[kind], row.name) };
    return build(definition, p);
  }
  p.control = { ...p.control, [kind]: without(p.control[kind], row.name) };
  if (!p.read.all) {
    p.read = { ...p.read, [kind]: withName(p.read[kind], row.name) };
  }
  const next = build(definition, p);
  const left = ownAccess(next, row, reg).control;
  if (left.length) {
    throw new AccessError(
      `${row.name} keeps Control through ${listText(left)}, so Read here ` +
        "would change nothing. Remove that first.",
    );
  }
  return next;
}

/** Take one target away: from `read`, from `control` and from the
 * inputs. An entity that keeps access through another target fails. */
export function removeTarget(
  definition: AgentDefinition,
  row: { kind: TargetKind; name: string },
  reg: Registry | null = null,
): AgentDefinition {
  checkAdmin(definition);
  let p = parts(definition);
  if (row.kind === "all") {
    if (!p.read.all && !p.control.all) return definition;
    p.read = { ...p.read, all: false };
    p.control = { ...p.control, all: false };
  } else {
    const kind = row.kind;
    p.read = { ...p.read, [kind]: without(p.read[kind], row.name) };
    p.control = { ...p.control, [kind]: without(p.control[kind], row.name) };
    if (kind === "entities" || kind === "devices") {
      p.inputs = { ...p.inputs, [kind]: without(p.inputs[kind], row.name) };
    }
  }
  if (build(definition, p) === definition) return definition;
  // With no target before, the inputs had no Read: they get none now.
  if (enabled(definition.tools.ha)) p = settle(p);
  const next = build(definition, p);
  if (row.kind === "entities") {
    const left = entitySources(next, row.name, reg);
    const stays = left.control.length ? left.control : left.read;
    if (stays.length) {
      throw new AccessError(
        `${row.name} keeps ${left.control.length ? "Control" : "Read"} ` +
          `through ${listText(stays)}. Remove that first.`,
      );
    }
  }
  return next;
}

/**
 * Give each entity Read or Control (`read.all` or `control.all`,
 * TASK-246). The app refuses `all` with a list in the same scope, so the
 * lists of that scope go: `all` holds each of their entities. The other
 * scope and the inputs stay. So "Read all, Control 4 entities" is
 * possible.
 */
export function addAll(
  definition: AgentDefinition,
  access: Access,
): AgentDefinition {
  checkAdmin(definition);
  const p = parts(definition);
  if (p.control.all || (access === "read" && p.read.all)) {
    throw new AccessError(
      "The agent already has all entities. Use its row instead.",
    );
  }
  if (access === "control") {
    p.control = { ...EMPTY_SCOPE, all: true };
    p.read = { ...p.read, all: false };
  } else {
    p.read = { ...EMPTY_SCOPE, all: true };
  }
  return build(definition, p);
}

/** The effect of a removal in words, when it cuts the HA access of the
 * agent: the row "All entities", or the last target. Null for another
 * removal. */
export function removalEffect(
  before: AgentDefinition,
  after: AgentDefinition,
  row: { kind: TargetKind },
): string | null {
  if (enabled(before.tools.ha) && !enabled(after.tools.ha)) {
    const services = before.tools.ha.services;
    const list =
      services.any || services.allow.length
        ? " The services go too: the app keeps no services without a target."
        : "";
    return (
      "The agent loses all Home Assistant access: it can read no entity " +
      `and call no service.${list}`
    );
  }
  if (row.kind === "all") {
    return (
      "The agent loses the access to all entities. It keeps only the " +
      "access of the other rows."
    );
  }
  return null;
}

/** True when the agent has a Control target. Without one, `services.any`
 * has no effect: the read path has no services limit. */
export function hasControl(definition: AgentDefinition): boolean {
  const ha = definition.tools.ha;
  return ha.admin || hasTarget(ha.control);
}

/** The effect on the services of a change that gives the agent its first
 * Control target. */
export interface FirstControl {
  /** `services.any` is on. It had no effect with no Control target, and
   * now it counts: the agent can call each direct service on the new
   * target. */
  any: boolean;
  /** The agent could read before. With a Control target, the read path
   * needs `services` too: without `any`, a data service on a Read row (for
   * example weather.get_forecasts) then needs a listed name. */
  closesRead: boolean;
}

/**
 * The effect of a first Control target, or null for another change. The
 * app applies the same rule to a harness request (`grants.merge`): there,
 * a first control turns `any` off unless the operator approves it. Here
 * the panel asks first (review M1 of TASK-248.2/248.3).
 */
export function firstControl(
  before: AgentDefinition,
  after: AgentDefinition,
): FirstControl | null {
  const b = before.tools.ha;
  const a = after.tools.ha;
  if (b.admin || a.admin || hasTarget(b.control) || !hasTarget(a.control))
    return null;
  const any = a.services.any;
  const closesRead = enabled(b);
  if (!any && !closesRead) return null;
  return { any, closesRead };
}

/** The text of the question before a first Control target. */
export function firstControlText(effect: FirstControl): string[] {
  const data =
    "With a Control row, a read data service such as " +
    "weather.get_forecasts on a Read row needs a listed name.";
  if (!effect.any) return [data];
  const lines = [
    "Any service is on. It had no effect with no Control row. Now the " +
      "agent can call each direct service (not the indirect ones) on the " +
      "new Control row.",
  ];
  if (effect.closesRead) lines.push(`If you turn Any service off: ${data}`);
  return lines;
}

/** The access of a domain row that the operator typed. */
function domainAccess(definition: AgentDefinition, name: string): Source[] {
  const { read, control } = definition.tools.ha;
  const found: Source[] = [];
  if (read.except?.domains?.includes(name)) return [];
  for (const scope of [control, read]) {
    if (scope.except?.domains?.includes(name)) continue;
    if (scope.all) found.push({ kind: "all", name: "" });
    if (scope.domains.includes(name)) found.push({ kind: "domains", name });
  }
  return found;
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
  checkAdmin(definition);
  checkException(definition, { kind, name }, access, reg);
  const has =
    kind === "entities"
      ? (() => {
          const s = entitySources(definition, name, reg);
          return s.control.length ? s.control : s.read;
        })()
      : domainAccess(definition, name);
  if (has.length) {
    throw new AccessError(
      `The agent already has access to ${name} through ${listText(has)}. ` +
        "Use its row instead.",
    );
  }
  return setAccess(definition, { kind, name }, access, reg);
}

/**
 * Services that run other actions or select other things through their
 * data. `services.any` and a wildcard never permit them: each needs its
 * exact name in `services.allow`. A copy of `INDIRECT_DOMAINS` of the app
 * (`components/hagentd/src/hagent_app/agents/definition.py`).
 */
export const INDIRECT_DOMAINS: ReadonlySet<string> = new Set([
  "script",
  "automation",
  "scene",
  "homeassistant",
  "shell_command",
  "rest_command",
  "python_script",
  "pyscript",
  "hassio",
  "notify",
  "recorder",
  "zwave_js",
  "zha",
  "matter",
  "knx",
  "mqtt",
  "group",
  "logger",
  "system_log",
  "backup",
  "hagent",
]);

const SERVICE = /^([a-z0-9_]+)\.([a-z0-9_]+|\*)$/;

/** True when `name` is a service that `any` never permits. */
export function isIndirect(name: string): boolean {
  return INDIRECT_DOMAINS.has(name.split(".", 1)[0] ?? "");
}

function checkServices(definition: AgentDefinition) {
  checkAdmin(definition);
  if (!enabled(definition.tools.ha)) {
    throw new AccessError(
      "The services need a Read or Control target. Add one first.",
    );
  }
}

function withServices(
  definition: AgentDefinition,
  services: { any: boolean; allow: string[] },
): AgentDefinition {
  return build(definition, { ...parts(definition), services });
}

/** Turn "Any service" on or off (`services.any`). The list stays: it
 * names the indirect services, which `any` never permits. */
export function setAnyService(
  definition: AgentDefinition,
  any: boolean,
): AgentDefinition {
  checkServices(definition);
  const { allow } = definition.tools.ha.services;
  return withServices(definition, { any, allow: [...allow] });
}

/** Add a service (`domain.service` or `domain.*`) to `services.allow`. */
export function addService(
  definition: AgentDefinition,
  name: string,
): AgentDefinition {
  const match = SERVICE.exec(name);
  if (!match) {
    throw new AccessError(
      `${name} is not a service (light.turn_on) or a domain wildcard ` +
        "(light.*).",
    );
  }
  if (match[2] === "*" && isIndirect(name)) {
    throw new AccessError(
      `${name}: a wildcard never permits a ${match[1] ?? ""} service. Add ` +
        "each service by its full name.",
    );
  }
  checkServices(definition);
  const { any, allow } = definition.tools.ha.services;
  if (allow.includes(name)) {
    throw new AccessError(`${name} is already in the list.`);
  }
  return withServices(definition, { any, allow: [...allow, name] });
}

/** Take a service out of `services.allow`. */
export function removeService(
  definition: AgentDefinition,
  name: string,
): AgentDefinition {
  checkAdmin(definition);
  const { any, allow } = definition.tools.ha.services;
  return withServices(definition, { any, allow: without(allow, name) });
}
