/** TASK-210.28: the HA rows of the /permissions panel. TASK-248.1: the
 * rows read the new form of `tools.ha`. TASK-248.3: each edit maps a row
 * directly to `read` or `control`, and the services are a separate part. */
import { describe, expect, it } from "vitest";
import type { AgentDefinition, Catalog, HaScope } from "../../api/types";
import { DEFAULTS } from "../../test/fakeApi";
import {
  AccessError,
  addAll,
  addService,
  addTarget,
  canRemove,
  canSwitch,
  entitySources,
  firstControl,
  firstControlText,
  hasControl,
  haRows,
  registryOf,
  removalEffect,
  removeService,
  removeTarget,
  setAccess,
  setAnyService,
  type Access,
  type TargetKind,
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
 * give it (`components/hagentd/src/hagent_app/tools/scope.py`). 2: Control. 1: Read. 0:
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
      (k) => scope[k as keyof Omit<HaScope, "all" | "except">].length > 0,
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

/** The entities that the property test checks. */
const UNIVERSE = [
  "sun.sun",
  "zone.home",
  "light.hall",
  "light.porch",
  "light.kitchen",
  "light.garage",
  "switch.fan",
  "switch.heater",
  "lock.front_door",
  "lock.garage",
  "camera.bedroom",
  "person.alex",
  "sensor.own",
  "new.one",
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

/** The members of a row: the entities whose access the change may move. */
function inRow(row: { kind: TargetKind; name: string }, e: string): boolean {
  if (row.kind === "all") return true;
  if (row.kind === "entities") return e === row.name;
  if (row.kind === "domains") return e.split(".")[0] === row.name;
  return members(row.kind, row.name).includes(e);
}

/** The rule: a change gives or takes access only for the changed row. The
 * services change only when the last target goes. */
function expectOnlyRow(
  before: AgentDefinition,
  after: AgentDefinition,
  row: { kind: TargetKind; name: string },
  access: Access | null,
) {
  for (const e of UNIVERSE) {
    const was = oracle(before, e);
    const now = oracle(after, e);
    const what = `${e} after ${row.kind} ${row.name} ${String(access)} on ${JSON.stringify(before.tools.ha)}`;
    if (access === null) {
      // A removal takes access away and never gives it.
      if (row.kind === "entities" && e === row.name) expect(now, what).toBe(0);
      else expect(now, what).toBeLessThanOrEqual(was);
    } else if (!inRow(row, e)) {
      expect(now, what).toBe(was);
    } else {
      expect(now, what).toBeLessThanOrEqual(Math.max(was, RANK[access]));
    }
  }
  const left = after.tools.ha;
  const empty =
    !left.read.all && !left.control.all && haRows(after, REG).length === 0;
  if (!empty) expect(left.services).toEqual(before.tools.ha.services);
  expect(after.tools.self).toBe(before.tools.self);
}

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

  it("changes only the changed row and never the services (each case)", () => {
    for (const before of CASES) {
      const targets: { kind: TargetKind; name: string }[] = [
        ...haRows(before, REG),
        ...NAMES.map((name) => ({
          kind: name.includes(".")
            ? ("entities" as const)
            : ("domains" as const),
          name,
        })),
        { kind: "all", name: "" },
        { kind: "areas", name: "kitchen" },
        { kind: "labels", name: "secure" },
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

  it("maps a switch directly to read or control, with no level step", () => {
    // Read all, control two entities: Control of a third entity adds only
    // that entity (the TASK-248 case).
    const d = CASES[CASES.length - 1] as AgentDefinition;
    const after = setAccess(
      d,
      { kind: "entities", name: "light.porch" },
      "control",
      REG,
    );
    expect(after.tools.ha.read).toEqual({ ...EMPTY, all: true });
    expect(after.tools.ha.control.entities).toEqual([
      "light.hall",
      "lock.front_door",
      "light.porch",
    ]);
    expect(after.tools.ha.services).toEqual(d.tools.ha.services);
    // Back to Read: the read scope already holds it through all.
    const back = setAccess(
      after,
      { kind: "entities", name: "light.porch" },
      "read",
      REG,
    );
    expect(back.tools.ha).toEqual(d.tools.ha);
    // An entity moves between the two lists.
    const one = def("read", { entities: ["sun.sun", "light.hall"] });
    const c = setAccess(
      one,
      { kind: "entities", name: "light.hall" },
      "control",
    );
    expect(c.tools.ha.read.entities).toEqual(["sun.sun"]);
    expect(c.tools.ha.control.entities).toEqual(["sensor.own", "light.hall"]);
    const r = setAccess(c, { kind: "entities", name: "light.hall" }, "read");
    expect(r.tools.ha.read.entities).toEqual(["sun.sun", "light.hall"]);
    expect(r.tools.ha.control.entities).toEqual(["sensor.own"]);
    // An area and all entities switch too.
    const area = def("read", { areas: ["kitchen"] }, [], [], { outputs: [] });
    const ac = setAccess(area, { kind: "areas", name: "kitchen" }, "control");
    expect(ac.tools.ha.control.areas).toEqual(["kitchen"]);
    expect(ac.tools.ha.read.areas).toEqual([]);
    const all = def("read", { all: true }, [], [], { outputs: [] });
    const allC = setAccess(all, { kind: "all", name: "" }, "control");
    expect(allC.tools.ha.control.all).toBe(true);
    expect(allC.tools.ha.read.all).toBe(false);
  });

  it("refuses a Read that another target's Control makes useless", () => {
    const garage = def("control", {
      labels: ["secure"],
      entities: ["lock.garage"],
    });
    expect(() =>
      setAccess(garage, { kind: "entities", name: "lock.garage" }, "read", REG),
    ).toThrow(/keeps Control through label secure/);
    const all = def("control", { all: true });
    expect(() =>
      setAccess(all, { kind: "domains", name: "light" }, "read", REG),
    ).toThrow(/keeps Control through all entities/);
    const floor = def("control", {
      entities: ["light.hall"],
      floors: ["ground"],
    });
    expect(() => addTarget(floor, "switch.fan", "read", REG)).toThrow(
      /already has access to switch\.fan through floor ground/,
    );
  });

  it("starts from no target: the inputs go, as they gave no Read", () => {
    const d = def("none", {}, ["lock.front_door", "camera.bedroom"], [], {
      outputs: [],
    });
    for (const access of ["read", "control"] as const) {
      const after = addTarget(d, "sun.sun", access, REG);
      expect(after.inputs.entities).toEqual([]);
      expect(oracle(after, "lock.front_door")).toBe(0);
      expect(oracle(after, "sun.sun")).toBe(RANK[access]);
    }
  });

  it("removes the last target: the inputs keep Read, else the services go", () => {
    const d = def("control", { entities: ["light.hall"] }, ["sun.sun"], [], {
      outputs: [],
    });
    const after = removeTarget(d, { kind: "entities", name: "light.hall" });
    expect(after.tools.ha.read.entities).toEqual(["sun.sun"]);
    expect(after.inputs.entities).toEqual(["sun.sun"]);
    expect(after.tools.ha.services).toEqual(d.tools.ha.services);
    expect(removalEffect(d, after, { kind: "entities" })).toBeNull();
    const none = removeTarget(after, { kind: "entities", name: "sun.sun" });
    expect(none.tools.ha.read.entities).toEqual([]);
    expect(none.tools.ha.services).toEqual({ any: false, allow: [] });
    expect(removalEffect(after, none, { kind: "entities" })).toMatch(
      /loses all Home Assistant access.*The services go too/,
    );
  });

  it("adds all entities with Read or Control in its own scope (TASK-246)", () => {
    const d = def("control", { entities: ["light.hall"] }, [], [], {
      outputs: [],
    });
    const read = addAll(d, "read");
    expect(read.tools.ha.read).toEqual({ ...EMPTY, all: true });
    expect(read.tools.ha.control.entities).toEqual(["light.hall"]);
    const control = addAll(d, "control");
    expect(control.tools.ha.control).toEqual({ ...EMPTY, all: true });
    expect(() => addAll(control, "read")).toThrow(AccessError);
    const effect = removalEffect(
      read,
      removeTarget(read, { kind: "all", name: "" }),
      { kind: "all" },
    );
    expect(effect).toMatch(/loses the access to all entities/);
  });

  it("refuses each HA change for admin", () => {
    const d = def("admin", {}, [], [], { outputs: [] });
    for (const row of haRows(d, REG)) {
      expect(canSwitch(d, row)).toBe(false);
      expect(canRemove(d, row)).toBe(false);
    }
    expect(() => addTarget(d, "sun.sun", "read", REG)).toThrow(/admin/);
    expect(() => addAll(d, "read")).toThrow(AccessError);
    expect(() => setAnyService(d, true)).toThrow(AccessError);
    expect(() => addService(d, "light.turn_on")).toThrow(AccessError);
  });

  it("keeps the rights on the automations", () => {
    const d = def("control", { entities: ["light.hall"] }, [], []);
    const automations = {
      view: true,
      run: { all: false, entities: ["automation.night"] },
      propose: true,
      change: false,
    };
    d.tools.ha.automations = automations;
    const service = setAnyService(d, !d.tools.ha.services.any);
    const target = addTarget(d, "sun.sun", "read", REG);
    for (const after of [service, target]) {
      expect(after).not.toBe(d);
      expect(after.tools.ha.automations).toEqual(automations);
    }
  });

  it("edits the services: any, add and remove", () => {
    const d = def(
      "control",
      { entities: ["light.hall"] },
      [],
      ["light.turn_on"],
    );
    expect(d.tools.ha.services).toEqual({
      any: false,
      allow: ["light.turn_on"],
    });
    const any = setAnyService(d, true);
    expect(any.tools.ha.services).toEqual({
      any: true,
      allow: ["light.turn_on"],
    });
    expect(any.tools.ha.control).toEqual(d.tools.ha.control);
    const script = addService(any, "script.night_mode");
    expect(script.tools.ha.services.allow).toEqual([
      "light.turn_on",
      "script.night_mode",
    ]);
    expect(addService(script, "light.*").tools.ha.services.allow).toContain(
      "light.*",
    );
    expect(() => addService(script, "script.*")).toThrow(/wildcard never/);
    expect(() => addService(script, "Turn on")).toThrow(/not a service/);
    expect(() => addService(script, "light.turn_on")).toThrow(/already/);
    const removed = removeService(script, "light.turn_on");
    expect(removed.tools.ha.services.allow).toEqual(["script.night_mode"]);
    // With no target, the app refuses services.
    const none = def("none", {}, [], [], { outputs: [] });
    expect(() => setAnyService(none, true)).toThrow(/Read or Control target/);
    expect(() => addService(none, "light.turn_on")).toThrow(AccessError);
  });
});

describe("a first Control target (review M1 of TASK-248.2/248.3)", () => {
  const reader = def("read", { entities: ["sun.sun"] }, [], [], {
    outputs: [],
  });

  it("names the latent Any service and the read data services", () => {
    expect(hasControl(reader)).toBe(false);
    const next = setAccess(
      reader,
      { kind: "entities", name: "sun.sun" },
      "control",
    );
    expect(hasControl(next)).toBe(true);
    const effect = firstControl(reader, next);
    expect(effect).toEqual({ any: true, closesRead: true });
    if (!effect) throw new Error("no effect");
    const text = firstControlText(effect);
    expect(text[0]).toMatch(/^Any service is on/);
    expect(text[1]).toMatch(/^If you turn Any service off: .*weather/);
    // Any service off: only the read data services.
    const off = setAnyService(reader, false);
    const found = firstControl(off, addAll(off, "control"));
    expect(found).toEqual({ any: false, closesRead: true });
    if (!found) throw new Error("no effect");
    expect(firstControlText(found)).toEqual([
      "With a Control row, a read data service such as " +
        "weather.get_forecasts on a Read row needs a listed name.",
    ]);
  });

  it("is null for a later Control target and for a Read target", () => {
    const control = def("control", { entities: ["light.hall"] });
    const next = addTarget(control, "lock.front_door", "control");
    expect(firstControl(control, next)).toBeNull();
    expect(firstControl(reader, addTarget(reader, "light.hall", "read"))).toBe(
      null,
    );
  });

  it("names only Any service when the agent could read nothing", () => {
    const none = def("none", {}, [], [], { outputs: [] });
    const next = addTarget(none, "light.hall", "control");
    expect(firstControl(none, next)).toEqual({ any: true, closesRead: false });
  });
});

it("subtracts each kind of exception and keeps the rules across edits", () => {
  const d = def("control", {
    domains: ["light"],
    except: { devices: ["dev1"], labels: ["night"] },
  });
  d.tools.ha.read = {
    ...EMPTY,
    entities: ["light.hall"],
    except: { entities: ["light.kitchen"], domains: ["lock"] },
  };
  const all = addAll(d, "control");
  expect(all.tools.ha.control.except).toEqual(d.tools.ha.control.except);
  expect(all.tools.ha.read.except).toEqual(d.tools.ha.read.except);
  for (const name of ["light.porch", "light.kitchen", "lock.garage"]) {
    expect(entitySources(all, name, REG)).toEqual({ control: [], read: [] });
  }
  expect(entitySources(all, "light.garage", REG).control).toHaveLength(1);
  expect(haRows(all, REG)).toContainEqual(
    expect.objectContaining({ name: "light.hall", access: "read" }),
  );
  expect(() => addTarget(all, "light.kitchen", "control", REG)).toThrow(
    /exception/,
  );
});

it.each(["all", "domains", "areas", "floors", "devices", "labels"] as const)(
  "keeps Control exceptions on a move to Read for %s",
  (kind) => {
    const name = {
      all: "",
      domains: "light",
      areas: "kitchen",
      floors: "ground",
      devices: "dev1",
      labels: "night",
    }[kind];
    const before = def(
      "control",
      {
        [kind]: kind === "all" ? true : [name],
        except: { entities: ["light.kitchen", "light.hall", "light.porch"] },
      },
      [],
      [],
      { outputs: [] },
    );
    before.tools.ha.read = { ...EMPTY, except: { entities: ["light.other"] } };
    const after = setAccess(before, { kind, name }, "read", REG);
    expect(after.tools.ha.read.except?.entities).toEqual([
      "light.other",
      "light.kitchen",
      "light.hall",
      "light.porch",
    ]);
    expect(after.tools.ha.control.except).toEqual(
      before.tools.ha.control.except,
    );
    for (const entity of ["light.kitchen", "light.hall", "light.porch"]) {
      expect(entitySources(after, entity, REG).read).toEqual([]);
    }
  },
);

it("can read a domain outside Control and refuses a blocked grant", () => {
  const d = def(
    "control",
    { all: true, except: { domains: ["lock"] } },
    [],
    [],
    { outputs: [] },
  );
  const next = addTarget(d, "lock", "read", REG);
  expect(next.tools.ha.read.domains).toEqual(["lock"]);
  expect(entitySources(next, "lock.garage", REG).control).toEqual([]);
  expect(entitySources(next, "lock.garage", REG).read).toHaveLength(1);
  expect(() => addTarget(d, "lock", "control", REG)).toThrow(/exception/);
  const blocked = def("read", { all: true, except: { domains: ["lock"] } });
  expect(() => addTarget(blocked, "lock", "control", REG)).toThrow(/exception/);
});

it.each(["devices", "labels", "domains"] as const)(
  "keeps blocked %s rows removable",
  (kind) => {
    const d = def(
      "control",
      { [kind]: ["x"], except: { [kind]: ["x"] } },
      [],
      [],
      { outputs: [] },
    );
    expect(haRows(d, REG)).toContainEqual(
      expect.objectContaining({ kind, name: "x", blocked: true }),
    );
    expect(
      removeTarget(d, { kind, name: "x" }, REG).tools.ha.control[kind],
    ).toEqual([]);
    expect(() => setAccess(d, { kind, name: "x" }, "control", REG)).toThrow(
      /exception/,
    );
  },
);
