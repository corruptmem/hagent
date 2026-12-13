/** TASK-210.28: the HA rows of the /permissions panel and their changes. */
import { describe, expect, it } from "vitest";
import type {
  AgentDefinition,
  Catalog,
  HaLevel,
  HaScope,
} from "../../api/types";
import { DEFAULTS } from "../../test/fakeApi";
import {
  AccessError,
  addAll,
  addTarget,
  haRows,
  registryOf,
  removalEffect,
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

const UNIVERSE = [
  "sun.sun",
  "zone.home",
  "light.hall",
  "light.porch",
  "light.kitchen",
  "switch.fan",
  "switch.heater",
  "person.alex",
  "lock.front_door",
  "lock.back_door",
  "lock.garage",
  "light.garage",
  "camera.bedroom",
  "sensor.own",
  "new.one",
];

/**
 * The access of one entity, as `agent_scope`, `check_read` and the
 * outputs path of the app give it (`app/src/hagent_app/tools/scope.py`).
 * 2: Control. 1: Read. 0: nothing. This table does not use `haAccess.ts`.
 */
function oracle(d: AgentDefinition, e: string): 0 | 1 | 2 {
  const { level, scope } = d.tools.ha;
  if (level === "admin") return 2;
  const output = d.outputs.includes(e);
  const scoped =
    (level === "read" || level === "control") &&
    (scope.all ||
      scope.entities.includes(e) ||
      scope.domains.includes(e.split(".")[0] ?? "") ||
      (Object.keys(TABLE) as Group[]).some((k) =>
        scope[k].some((id) => members(k, id).includes(e)),
      ));
  if (output || (level === "control" && scoped)) return 2;
  const read =
    scoped ||
    d.inputs.entities.includes(e) ||
    d.inputs.devices.some((id) => members("devices", id).includes(e));
  // `check_read` needs the level read, control or admin.
  return (level === "read" || level === "control") && read ? 1 : 0;
}

const RANK: Record<Access, 1 | 2> = { read: 1, control: 2 };

/** The rule: a change gives or takes access only for the changed row, and
 * the services list never changes. */
function expectOnlyRow(
  before: AgentDefinition,
  after: AgentDefinition,
  row: { kind: string; name: string },
  access: Access | null,
) {
  const changed = (e: string) =>
    (row.kind === "entities" && e === row.name) ||
    (row.kind === "domains" && e.split(".")[0] === row.name);
  for (const e of UNIVERSE) {
    const was = oracle(before, e);
    const now = oracle(after, e);
    const what = `${e} after ${row.kind} ${row.name} ${String(access)}`;
    if (access === null) {
      // A removal takes access away: from the row, and from the members of
      // a removed device, area, floor or label. It never gives access.
      if (row.kind === "entities" && e === row.name) expect(now, what).toBe(0);
      else expect(now, what).toBeLessThanOrEqual(was);
    } else if (!changed(e)) {
      expect(now, what).toBe(was);
    } else {
      expect(now, what).toBeLessThanOrEqual(Math.max(was, RANK[access]));
    }
  }
  expect(after.tools.ha.services).toEqual(before.tools.ha.services);
  expect(after.outputs).toEqual(before.outputs);
  expect(after.tools.self).toBe(before.tools.self);
}

function def(
  level: HaLevel,
  scope: Partial<HaScope> = {},
  inputs: string[] = [],
  services: string[] = [],
  extra: { devices?: string[]; outputs?: string[] } = {},
): AgentDefinition {
  return {
    ...DEFAULTS,
    kind: "machine",
    tools: {
      ...DEFAULTS.tools,
      ha: { level, scope: { ...EMPTY, ...scope }, services },
    },
    inputs: { entities: inputs, devices: extra.devices ?? [] },
    outputs: extra.outputs ?? ["sensor.own"],
  };
}

const CASES: AgentDefinition[] = [
  def("none"),
  def("none", {}, ["lock.front_door", "camera.bedroom"]),
  def("none", {}, [], [], { devices: ["dev1"], outputs: ["switch.heater"] }),
  def("read", { entities: ["sun.sun", "zone.home"] }),
  def("read", { entities: ["sun.sun"], domains: ["person"] }),
  def("read", { entities: ["sun.sun"] }, [], ["weather.get_forecasts"]),
  def("read", { entities: ["sun.sun"], devices: ["dev1"] }),
  def("read", { all: true }),
  def("read", { labels: ["night"] }, ["sun.sun"]),
  def("control", { entities: ["light.hall"] }, ["sun.sun"]),
  def("control", { entities: ["light.hall", "light.porch"] }, ["sun.sun"]),
  def("control", { domains: ["light"] }, ["sun.sun"], ["light.turn_on"]),
  def("control", { domains: ["lock"] }, [], ["lock.lock"]),
  def("control", { entities: ["lock.front_door"] }, [], ["lock.lock"]),
  def("control", { entities: ["light.hall"], areas: ["kitchen"] }, [], [], {
    devices: ["dev1"],
  }),
  def("control", { entities: ["light.hall"] }, ["switch.heater"], [], {
    outputs: ["switch.heater"],
  }),
  def("control", { entities: ["lock.front_door"], domains: ["lock"] }),
  def("control", { entities: ["light.hall"], floors: ["ground"] }),
  def("control", { all: true }),
  def("control", { labels: ["secure"], entities: ["lock.garage"] }),
];
const NAMES = [
  "sun.sun",
  "light.hall",
  "light.porch",
  "switch.fan",
  "switch.heater",
  "lock.front_door",
  "lock.garage",
  "camera.bedroom",
  "person",
  "light",
  "lock",
  "new.one",
];

function attempt(change: () => AgentDefinition): AgentDefinition | null {
  try {
    return change();
  } catch (err) {
    expect(err).toBeInstanceOf(AccessError);
    return null;
  }
}

describe("haAccess", () => {
  it("changes only the changed row and never the services (each case)", () => {
    for (const before of CASES) {
      const rows = haRows(before, REG);
      const targets = [
        ...rows,
        ...NAMES.map((name) => ({
          kind: name.includes(".")
            ? ("entities" as const)
            : ("domains" as const),
          name,
        })),
      ];
      for (const target of targets) {
        for (const access of ["read", "control"] as const) {
          const after = attempt(() => setAccess(before, target, access, REG));
          if (after) expectOnlyRow(before, after, target, access);
          const added =
            target.kind === "entities" || target.kind === "domains"
              ? attempt(() => addTarget(before, target.name, access, REG))
              : null;
          if (added) expectOnlyRow(before, added, target, access);
        }
        const removed = attempt(() => removeTarget(before, target, REG));
        if (removed && removed !== before) {
          expectOnlyRow(before, removed, target, null);
        }
      }
    }
  });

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

  it("keeps the services limit through Read and Control (B1)", () => {
    const d = def("control", { domains: ["lock"] }, [], ["lock.lock"]);
    expect(haRows(d, REG)[0]).toMatchObject({
      name: "lock",
      access: "control",
      limit: ["lock.lock"],
    });
    expect(() =>
      setAccess(d, { kind: "domains", name: "lock" }, "read"),
    ).toThrow(/services list \(lock\.lock\)/);
    expect(() => removeTarget(d, { kind: "domains", name: "lock" })).toThrow(
      AccessError,
    );
    // With no list, the round trip gives the first definition again.
    const free = def("control", { domains: ["lock"] });
    const read = setAccess(free, { kind: "domains", name: "lock" }, "read");
    expect(read.tools.ha.level).toBe("read");
    const back = setAccess(read, { kind: "domains", name: "lock" }, "control");
    expect(back.tools.ha).toEqual(free.tools.ha);
  });

  it("starts from nothing at the level none (B2)", () => {
    const d = def("none", {}, ["lock.front_door", "camera.bedroom"]);
    expect(haRows(d, REG)).toEqual([
      expect.objectContaining({
        name: "sensor.own",
        via: { kind: "output", name: "sensor.own" },
      }),
    ]);
    for (const access of ["read", "control"] as const) {
      const after = addTarget(d, "sun.sun", access, REG);
      expect(after.inputs.entities).toEqual([]);
      expect(oracle(after, "lock.front_door")).toBe(0);
      expect(oracle(after, "sun.sun")).toBe(RANK[access]);
    }
  });

  it("shows Control from an output or a target, and refuses a Read with no effect (I2)", () => {
    const out = def(
      "control",
      { entities: ["light.hall"] },
      ["switch.heater"],
      [],
      {
        outputs: ["switch.heater"],
      },
    );
    const heater = haRows(out, REG).find((r) => r.name === "switch.heater");
    expect(heater).toMatchObject({
      access: "control",
      via: { kind: "output" },
      limit: [],
    });
    expect(() =>
      setAccess(out, { kind: "entities", name: "switch.heater" }, "read", REG),
    ).toThrow(/keeps Control through output/);
    // The panel cannot remove an output: the text says where to change it.
    expect(() =>
      removeTarget(out, { kind: "entities", name: "switch.heater" }, REG),
    ).toThrow(
      /keeps Control through output\. The field outputs of the definition holds the output/,
    );
    // A label on an area holds the entities of the area (I2).
    const garage = def("control", {
      labels: ["secure"],
      entities: ["lock.garage"],
    });
    expect(haRows(garage, REG)).toContainEqual(
      expect.objectContaining({ name: "lock.garage", access: "control" }),
    );
    expect(() =>
      setAccess(garage, { kind: "entities", name: "lock.garage" }, "read", REG),
    ).toThrow(/keeps Control through label secure/);

    const lock = def("control", {
      entities: ["lock.front_door"],
      domains: ["lock"],
    });
    expect(() =>
      setAccess(
        lock,
        { kind: "entities", name: "lock.front_door" },
        "read",
        REG,
      ),
    ).toThrow(/keeps Control through lock/);
    const floor = def("control", {
      entities: ["light.hall"],
      floors: ["ground"],
    });
    expect(() => addTarget(floor, "switch.fan", "read", REG)).toThrow(
      /already has Control of switch\.fan through floor ground/,
    );
    expect(
      haRows(def("read", { labels: ["night"] }, ["light.hall"]), REG),
    ).toContainEqual(
      expect.objectContaining({ name: "light.hall", access: "read" }),
    );
  });

  it("refuses to add what all entities already give (N4)", () => {
    for (const level of ["read", "control"] as const) {
      const d = def(level, { all: true });
      expect(() => addTarget(d, "sun.sun", "read", REG)).toThrow(
        /already has .* of sun\.sun through all entities/,
      );
      expect(() => addTarget(d, "light", "control", REG)).toThrow(AccessError);
    }
    const control = def("control", { all: true });
    expect(() =>
      setAccess(control, { kind: "entities", name: "sun.sun" }, "read", REG),
    ).toThrow(/keeps Control through all entities/);
    expect(
      setAccess(control, { kind: "entities", name: "sun.sun" }, "control", REG),
    ).toBe(control);
    const read = def("read", { all: true });
    expect(
      setAccess(read, { kind: "entities", name: "sun.sun" }, "read", REG),
    ).toBe(read);
  });

  it("moves an entity between the scope and the inputs at control", () => {
    const d = def("control", { entities: ["light.hall", "light.porch"] });
    const read = setAccess(d, { kind: "entities", name: "light.hall" }, "read");
    expect(read.tools.ha.scope.entities).toEqual(["light.porch"]);
    expect(read.inputs.entities).toEqual(["light.hall"]);
    const back = setAccess(
      read,
      { kind: "entities", name: "light.hall" },
      "control",
    );
    expect(back.tools.ha.scope.entities).toEqual(["light.porch", "light.hall"]);
    expect(back.inputs.entities).toEqual([]);
  });

  it("rises from read to control for one entity only", () => {
    const d = def("read", { entities: ["sun.sun", "light.hall"] });
    const after = setAccess(
      d,
      { kind: "entities", name: "light.hall" },
      "control",
    );
    expect(after.tools.ha).toEqual({
      level: "control",
      scope: { ...EMPTY, entities: ["light.hall"] },
      services: [],
    });
    expect(after.inputs.entities).toEqual(["sun.sun"]);
    // A read services list would limit control: the rise is refused.
    const listed = def(
      "read",
      { entities: ["light.hall"] },
      [],
      ["weather.get_forecasts"],
    );
    expect(() =>
      setAccess(listed, { kind: "entities", name: "light.hall" }, "control"),
    ).toThrow(AccessError);
  });

  it("refuses a rise that gives control of a domain, an area or all", () => {
    for (const d of [
      def("read", { entities: ["light.hall"], domains: ["person"] }),
      def("read", { entities: ["light.hall"], areas: ["kitchen"] }),
      def("read", { all: true }),
    ]) {
      expect(() =>
        setAccess(d, { kind: "entities", name: "light.hall" }, "control"),
      ).toThrow(AccessError);
    }
  });

  it("refuses Read of a domain while another target has control", () => {
    const d = def("control", { entities: ["light.hall"], domains: ["light"] });
    expect(() =>
      setAccess(d, { kind: "domains", name: "light" }, "read"),
    ).toThrow(AccessError);
    expect(() => addTarget(d, "person", "read")).toThrow(AccessError);
    // The only target with control becomes read with the level.
    const alone = def("control", { domains: ["light"] }, ["sun.sun"]);
    const after = setAccess(alone, { kind: "domains", name: "light" }, "read");
    expect(after.tools.ha.level).toBe("read");
    expect(after.inputs.entities).toEqual(["sun.sun"]);
  });

  it("removes the last target: the inputs become the read scope, else none", () => {
    const d = def("control", { entities: ["light.hall"] }, ["sun.sun"]);
    const after = removeTarget(d, { kind: "entities", name: "light.hall" });
    expect(after.tools.ha).toEqual({
      level: "read",
      scope: { ...EMPTY, entities: ["sun.sun"] },
      services: [],
    });
    expect(after.inputs.entities).toEqual([]);
    const none = removeTarget(after, { kind: "entities", name: "sun.sun" });
    expect(none.tools.ha.level).toBe("none");
  });

  it("adds an entity or a domain, and refuses another text", () => {
    const d = def("none");
    const read = addTarget(d, "sun.sun", "read");
    expect(read.tools.ha.level).toBe("read");
    expect(read.tools.ha.scope.entities).toEqual(["sun.sun"]);
    const control = addTarget(read, "light", "control");
    expect(control.tools.ha.scope.domains).toEqual(["light"]);
    expect(control.inputs.entities).toEqual(["sun.sun"]);
    expect(() => addTarget(d, "Light Hall", "read")).toThrow(AccessError);
    expect(() => addTarget(def("admin"), "sun.sun", "read")).toThrow(
      AccessError,
    );
  });

  it("adds all entities with Read or Control (TASK-246)", () => {
    // From the level none: the inputs had no effect, so they go.
    const fromNone = addAll(def("none", {}, ["sun.sun"]), "read");
    expect(fromNone.tools.ha).toEqual({
      level: "read",
      scope: { ...EMPTY, all: true },
      services: [],
    });
    expect(fromNone.inputs.entities).toEqual([]);
    expect(addAll(def("none"), "control").tools.ha.level).toBe("control");
    // The app refuses all with a list, so the lists go; the inputs stay.
    const read = addAll(
      def("read", { entities: ["sun.sun"], domains: ["person"] }, [
        "zone.home",
      ]),
      "read",
    );
    expect(read.tools.ha.scope).toEqual({ ...EMPTY, all: true });
    expect(read.inputs.entities).toEqual(["zone.home"]);
    const control = addAll(
      def("read", { entities: ["sun.sun"] }, ["zone.home"]),
      "control",
    );
    expect(control.tools.ha.level).toBe("control");
    expect(control.tools.ha.scope).toEqual({ ...EMPTY, all: true });
    // At control, the services limit stays.
    const limited = addAll(
      def("control", { entities: ["light.hall"] }, [], ["light.turn_on"]),
      "control",
    );
    expect(limited.tools.ha.services).toEqual(["light.turn_on"]);
    expect(haRows(limited)[0]).toMatchObject({
      kind: "all",
      access: "control",
    });
  });

  it("refuses all entities that would take Control or that it has (TASK-246)", () => {
    const control = def("control", { entities: ["light.hall"] });
    expect(() => addAll(control, "read")).toThrow(
      /would end the Control of the other targets/,
    );
    expect(() => addAll(def("read", { all: true }), "read")).toThrow(
      /already has all entities/,
    );
    expect(() => addAll(def("admin"), "read")).toThrow(AccessError);
    // A new level with a services list changes the meaning of the list.
    expect(() =>
      addAll(
        def("read", { entities: ["sun.sun"] }, [], ["weather.get_forecasts"]),
        "control",
      ),
    ).toThrow(AccessError);
  });

  it("names the effect of a removal that cuts the HA access (TASK-246)", () => {
    const all = def("read", { all: true });
    const row = { kind: "all" as const, name: "" };
    expect(removalEffect(all, removeTarget(all, row), row)).toMatch(
      /loses all Home Assistant access.*outputs keep Control/,
    );
    const withInputs = def("control", { all: true }, ["sun.sun"], [], {
      outputs: [],
    });
    const left = removeTarget(withInputs, row);
    expect(left.tools.ha.level).toBe("read");
    const text = removalEffect(withInputs, left, row);
    expect(text).toMatch(/loses the access to all entities/);
    expect(text).not.toMatch(/outputs/);
    const last = def("read", { entities: ["sun.sun"] });
    const sun = { kind: "entities" as const, name: "sun.sun" };
    expect(removalEffect(last, removeTarget(last, sun), sun)).toMatch(
      /loses all Home Assistant access/,
    );
    const two = def("read", { entities: ["sun.sun", "zone.home"] });
    expect(removalEffect(two, removeTarget(two, sun), sun)).toBeNull();
  });

  it("gives the same object back for a change with no effect", () => {
    const d = def("control", { entities: ["light.hall"] }, ["sun.sun"]);
    expect(
      setAccess(d, { kind: "entities", name: "light.hall" }, "control"),
    ).toBe(d);
    expect(setAccess(d, { kind: "entities", name: "sun.sun" }, "read")).toBe(d);
    expect(removeTarget(d, { kind: "entities", name: "nothing.here" })).toBe(d);
  });
});
