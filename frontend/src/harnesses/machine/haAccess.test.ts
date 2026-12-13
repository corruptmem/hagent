/** TASK-210.28: the HA rows of the /permissions panel. TASK-248.1: the
 * rows read the new form of `tools.ha`, and the panel makes no HA change
 * until TASK-248.3. */
import { describe, expect, it } from "vitest";
import type { AgentDefinition, Catalog, HaScope } from "../../api/types";
import { DEFAULTS } from "../../test/fakeApi";
import {
  AccessError,
  EDITS_OFF,
  addAll,
  addTarget,
  canRemove,
  canSwitch,
  haRows,
  registryOf,
  removeTarget,
  setAccess,
  type Access,
} from "./haAccess";

const EMPTY: HaScope = {
  all: false,
  entities: [],
  devices: [],
  areas: [],
  floors: [],
  labels: [],
  domains: [],
};

/** The registry of the tests: the members of each device, area, floor and
 * label. */
const TABLE = {
  devices: { dev1: ["light.porch", "switch.fan"] },
  areas: { kitchen: ["light.kitchen", "switch.fan"] },
  floors: { ground: ["light.kitchen", "switch.fan"] },
  // The label secure is on the area garage, so it holds its entities.
  labels: { night: ["light.hall"], secure: ["lock.garage", "light.garage"] },
} as const;
type Group = keyof typeof TABLE;

function members(kind: Group, id: string): readonly string[] {
  return (
    (TABLE[kind] as Record<string, readonly string[] | undefined>)[id] ?? []
  );
}

/** The same registry as an HA catalogue, for `registryOf`. */
const CATALOG: Catalog = {
  stale: false,
  entities: [
    entity("light.porch", "dev1", null, []),
    entity("switch.fan", "dev1", "kitchen", []),
    entity("light.kitchen", null, "kitchen", []),
    entity("light.hall", null, null, ["night"]),
    entity("lock.garage", null, "garage", []),
    entity("light.garage", null, "garage", []),
  ],
  devices: [{ id: "dev1", name: "Device 1", area_id: null, labels: [] }],
  areas: [
    { id: "kitchen", name: "Kitchen", floor_id: "ground", labels: [] },
    { id: "garage", name: "Garage", floor_id: null, labels: ["secure"] },
  ],
  floors: [{ id: "ground", name: "Ground" }],
  labels: [
    { id: "night", name: "Night" },
    { id: "secure", name: "Secure" },
  ],
  domains: [],
  services: [],
};
const REG = registryOf(CATALOG);

function entity(
  entity_id: string,
  device_id: string | null,
  area_id: string | null,
  labels: string[],
) {
  return {
    entity_id,
    name: entity_id,
    domain: entity_id.split(".")[0] ?? "",
    state: null,
    device_id,
    area_id,
    labels,
    disabled: false,
  };
}

/**
 * The access of one entity, as `agent_scope` and `check_read` of the app
 * give it (`app/src/hagent_app/tools/scope.py`). 2: Control. 1: Read. 0:
 * nothing. This table does not use `haAccess.ts`.
 */
function oracle(d: AgentDefinition, e: string): 0 | 1 | 2 {
  const { read, control, admin } = d.tools.ha;
  if (admin) return 2;
  const holds = (scope: HaScope) =>
    scope.all ||
    scope.entities.includes(e) ||
    scope.domains.includes(e.split(".")[0] ?? "") ||
    (Object.keys(TABLE) as Group[]).some((k) =>
      scope[k].some((id) => members(k, id).includes(e)),
    );
  const target = (scope: HaScope) =>
    scope.all ||
    ["entities", "domains", ...Object.keys(TABLE)].some(
      (k) => scope[k as keyof Omit<HaScope, "all">].length > 0,
    );
  // The inputs give read only to an agent with a read or control target.
  if (!target(read) && !target(control)) return 0;
  if (holds(control)) return 2;
  const readable =
    holds(read) ||
    d.inputs.entities.includes(e) ||
    d.inputs.devices.some((id) => members("devices", id).includes(e));
  return readable ? 1 : 0;
}

const RANK: Record<Access, 1 | 2> = { read: 1, control: 2 };

/** A definition of the old form (level, scope, services, outputs), as the
 * app converts it on load (`convert_legacy_ha`). */
function def(
  level: "none" | "read" | "control" | "admin",
  scope: Partial<HaScope> = {},
  inputs: string[] = [],
  services: string[] = [],
  extra: { devices?: string[]; outputs?: string[] } = {},
): AgentDefinition {
  const s: HaScope = { ...EMPTY, ...scope };
  const outputs = extra.outputs ?? ["sensor.own"];
  const ha =
    level === "admin"
      ? {
          read: EMPTY,
          control: EMPTY,
          services: { any: false, allow: [] },
          admin: true,
        }
      : {
          read: level === "read" ? s : EMPTY,
          control: {
            ...(level === "control" ? s : EMPTY),
            entities: [...(level === "control" ? s.entities : []), ...outputs],
          },
          services:
            level === "control" && services.length
              ? { any: false, allow: services }
              : { any: true, allow: level === "read" ? services : [] },
          admin: false,
        };
  return {
    ...DEFAULTS,
    kind: "machine",
    tools: { ...DEFAULTS.tools, ha },
    inputs: { entities: inputs, devices: extra.devices ?? [] },
  };
}

const CASES: AgentDefinition[] = [
  def("none"),
  def("none", {}, ["lock.front_door", "camera.bedroom"], [], { outputs: [] }),
  def("none", {}, [], [], { devices: ["dev1"], outputs: ["switch.heater"] }),
  def("read", { entities: ["sun.sun", "zone.home"] }),
  def("read", { entities: ["sun.sun"], domains: ["person"] }),
  def("read", { entities: ["sun.sun"] }, [], ["weather.get_forecasts"]),
  def("read", { entities: ["sun.sun"], devices: ["dev1"] }),
  def("read", { all: true }),
  def("read", { labels: ["night"] }, ["sun.sun"]),
  def("control", { entities: ["light.hall"] }, ["sun.sun"]),
  def("control", { domains: ["light"] }, ["sun.sun"], ["light.turn_on"]),
  def("control", { domains: ["lock"] }, [], ["lock.lock"]),
  def("control", { entities: ["light.hall"], areas: ["kitchen"] }, [], [], {
    devices: ["dev1"],
  }),
  def("control", { entities: ["light.hall"], floors: ["ground"] }),
  def("control", { all: true }),
  def("control", { labels: ["secure"], entities: ["lock.garage"] }),
  def("admin", {}, [], [], { outputs: [] }),
  // The new form: read all, control two entities.
  {
    ...def("read", { all: true }),
    tools: {
      ...DEFAULTS.tools,
      ha: {
        read: { ...EMPTY, all: true },
        control: { ...EMPTY, entities: ["light.hall", "lock.front_door"] },
        services: { any: true, allow: [] },
        admin: false,
      },
    },
  },
];

describe("haAccess", () => {
  it("shows the real access of each entity row", () => {
    for (const d of CASES) {
      for (const row of haRows(d, REG)) {
        if (row.kind !== "entities") continue;
        expect(
          oracle(d, row.name),
          `${row.name} in ${JSON.stringify(d.tools.ha)}`,
        ).toBe(RANK[row.access]);
      }
    }
  });

  it("lists each entity that a scope or an input names", () => {
    for (const d of CASES) {
      if (d.tools.ha.admin) continue;
      const shown = new Set(
        haRows(d, REG)
          .filter((r) => r.kind === "entities")
          .map((r) => r.name),
      );
      const { read, control } = d.tools.ha;
      for (const e of [
        ...read.entities,
        ...control.entities,
        ...d.inputs.entities,
      ]) {
        if (oracle(d, e) > 0) expect(shown, e).toContain(e);
      }
    }
  });

  it("shows one row with Control of all entities for admin", () => {
    expect(haRows(def("admin"), REG)).toEqual([
      expect.objectContaining({ kind: "all", access: "control" }),
    ]);
  });

  it("shows Control of an old output and the services limit", () => {
    const d = def("control", { domains: ["lock"] }, [], ["lock.lock"], {
      outputs: ["switch.heater"],
    });
    const rows = haRows(d, REG);
    expect(rows).toContainEqual(
      expect.objectContaining({
        name: "lock",
        access: "control",
        limit: ["lock.lock"],
      }),
    );
    expect(rows).toContainEqual(
      expect.objectContaining({
        name: "switch.heater",
        access: "control",
        limit: ["lock.lock"],
      }),
    );
  });

  it("gives the inputs no read without a read or control target", () => {
    const d = def("none", {}, ["lock.front_door"], [], { outputs: [] });
    expect(haRows(d, REG)).toEqual([]);
  });

  it("makes no HA change until TASK-248.3", () => {
    for (const d of CASES) {
      for (const row of haRows(d, REG)) {
        expect(canSwitch(d, row)).toBe(false);
        expect(canRemove(d, row)).toBe(false);
        expect(() => setAccess(d, row, "control", REG)).toThrow(AccessError);
        expect(() => removeTarget(d, row, REG)).toThrow(EDITS_OFF);
      }
      expect(canRemove(d)).toBe(false);
      expect(() => addAll(d, "read")).toThrow(AccessError);
      expect(() => addTarget(d, "light.porch", "read", REG)).toThrow(
        AccessError,
      );
    }
  });
});
