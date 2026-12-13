/**
 * The HA rows of the /permissions panel (TASK-210.28).
 *
 * TASK-248.1 changed `tools.ha` of the definition: a `read` scope, a
 * `control` scope, `services` (`any` and `allow`) and `admin`. The field
 * `outputs` is gone: its entities are control entities now. The access of
 * an entity follows `agent_scope` (`app/src/hagent_app/tools/scope.py`):
 *
 * - Control: a target of `control` holds the entity (the entity, its
 *   domain, a device, area, floor or label, or `all`). Each service must
 *   also pass `services`.
 * - Read: a target of `read` or of `control` holds the entity, or an input
 *   does, while the agent has at least one read or control target. Control
 *   implies read.
 * - `admin` gives each entity.
 *
 * The panel shows the rows and makes no HA change: TASK-248.3 brings the
 * edits for the new form. Each change function throws `AccessError` with
 * the reason. The app checks each saved definition (`PUT api/agents/{id}`).
 */
import type {
  AgentDefinition,
  Catalog,
  HaScope,
  HaTools,
} from "../../api/types";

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
}

/** A change that the panel does not make. The text tells the operator why. */
export class AccessError extends Error {}

/** The reason of each refused HA change until TASK-248.3. */
export const EDITS_OFF =
  "The Home Assistant edits of this panel are off: the app moved to " +
  "per-target Read and Control (TASK-248), and the panel gets the new " +
  "edits in TASK-248.3.";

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
  if (!enabled(ha)) return { control: [], read: [] };
  const control = holders(ha.control, entity, reg);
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
  const push = (row: HaRow | null) => {
    if (row === null || seen.has(`${row.kind} ${row.name}`)) return;
    seen.add(`${row.kind} ${row.name}`);
    rows.push(row);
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
        push(
          kind === "entities"
            ? entityRow(definition, name, reg)
            : target(kind, name, access),
        );
      }
    }
  }
  for (const name of definition.inputs.entities)
    push(entityRow(definition, name, reg));
  for (const name of definition.inputs.devices)
    push(target("devices", name, "read"));
  return rows;
}

function editsOff(): never {
  throw new AccessError(EDITS_OFF);
}

/** True when the panel can switch the row between Read and Control. Off
 * until TASK-248.3. */
export const canSwitch: (
  definition: AgentDefinition,
  row: HaRow,
) => boolean = () => false;

/** True when the panel can add or remove rows. Off until TASK-248.3. */
export const canRemove: (
  definition: AgentDefinition,
  row?: HaRow,
) => boolean = () => false;

/** Give one entity or domain Read or Control. Off until TASK-248.3. */
export const setAccess: (
  definition: AgentDefinition,
  row: { kind: TargetKind; name: string },
  access: Access,
  reg?: Registry | null,
) => AgentDefinition = editsOff;

/** Take one target away. Off until TASK-248.3. */
export const removeTarget: (
  definition: AgentDefinition,
  row: { kind: TargetKind; name: string },
  reg?: Registry | null,
) => AgentDefinition = editsOff;

/** Add all entities with Read or Control. Off until TASK-248.3. */
export const addAll: (
  definition: AgentDefinition,
  access: Access,
) => AgentDefinition = editsOff;

/** The effect of a removal in words. No removal until TASK-248.3. */
export const removalEffect: (
  before: AgentDefinition,
  after: AgentDefinition,
  row: { kind: TargetKind },
) => string | null = () => null;

/** Add an entity or a domain. Off until TASK-248.3. */
export const addTarget: (
  definition: AgentDefinition,
  name: string,
  access: Access,
  reg?: Registry | null,
) => AgentDefinition = editsOff;
