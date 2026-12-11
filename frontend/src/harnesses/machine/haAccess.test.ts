/** TASK-210.28: the HA rows of the /permissions panel and their changes. */
import { describe, expect, it } from "vitest";
import type { AgentDefinition, HaLevel, HaScope } from "../../api/types";
import { DEFAULTS } from "../../test/fakeApi";
import {
  AccessError,
  addTarget,
  haRows,
  removeTarget,
  setAccess,
  type Access,
  type HaRow,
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

function def(
  level: HaLevel,
  scope: Partial<HaScope> = {},
  inputs: string[] = [],
  services: string[] = [],
  devices: string[] = [],
): AgentDefinition {
  return {
    ...DEFAULTS,
    kind: "machine",
    tools: {
      ...DEFAULTS.tools,
      ha: { level, scope: { ...EMPTY, ...scope }, services },
    },
    inputs: { entities: inputs, devices },
    outputs: ["sensor.own"],
  };
}

/** Each target with the access that the definition gives it. Control
 * includes Read. */
function grants(d: AgentDefinition): Set<string> {
  const out = new Set<string>();
  for (const row of haRows(d)) {
    out.add(`read ${row.kind} ${row.name}`);
    if (row.access === "control") out.add(`control ${row.kind} ${row.name}`);
  }
  return out;
}

/** The invariant: the result gives nothing that the definition did not
 * give, apart from the row that the operator changed. */
function expectNoWidening(
  before: AgentDefinition,
  after: AgentDefinition,
  row?: { kind: string; name: string; access: Access },
) {
  const old = grants(before);
  const allowed = new Set(old);
  if (row) {
    allowed.add(`read ${row.kind} ${row.name}`);
    if (row.access === "control")
      allowed.add(`control ${row.kind} ${row.name}`);
  }
  for (const grant of grants(after)) {
    expect(allowed.has(grant), grant).toBe(true);
  }
  // Fields that the panel does not change stay.
  expect(after.outputs).toEqual(before.outputs);
  expect(after.tools.self).toBe(before.tools.self);
}

const CASES: AgentDefinition[] = [
  def("none"),
  def("read", { entities: ["sun.sun", "zone.home"] }),
  def("read", { entities: ["sun.sun"], domains: ["person"] }),
  def("read", { entities: ["sun.sun"] }, [], ["weather.get_forecasts"]),
  def("read", { entities: ["sun.sun"], devices: ["dev1"] }),
  def("read", { all: true }),
  def("control", { entities: ["light.hall"] }, ["sun.sun"]),
  def("control", { entities: ["light.hall", "light.porch"] }, ["sun.sun"]),
  def("control", { domains: ["light"] }, ["sun.sun"], ["light.turn_on"]),
  def(
    "control",
    { entities: ["light.hall"], areas: ["kitchen"] },
    [],
    [],
    ["d"],
  ),
];
const NAMES = [
  "sun.sun",
  "light.hall",
  "light.porch",
  "person",
  "light",
  "new.one",
];

describe("haAccess", () => {
  it("never gives more than the changed row (each case and change)", () => {
    for (const before of CASES) {
      const rows: HaRow[] = haRows(before);
      const targets = [
        ...rows,
        ...NAMES.map((name) => ({
          kind: name.includes(".") ? "entities" : "domains",
          name,
          access: "read",
        })),
      ] as HaRow[];
      for (const target of targets) {
        for (const access of ["read", "control"] as const) {
          let after: AgentDefinition | null = null;
          try {
            after =
              target.kind === "entities" || target.kind === "domains"
                ? setAccess(before, target, access)
                : null;
          } catch (err) {
            expect(err).toBeInstanceOf(AccessError);
          }
          if (after) expectNoWidening(before, after, { ...target, access });
        }
        const removed = removeTarget(before, target);
        expectNoWidening(before, removed);
        expect(
          haRows(removed).some(
            (r) => r.kind === target.kind && r.name === target.name,
          ),
        ).toBe(false);
      }
    }
  });

  it("shows the scope with the level, and the inputs as Read", () => {
    const d = def("control", { entities: ["light.hall"] }, ["sun.sun"]);
    expect(haRows(d)).toEqual([
      { kind: "entities", name: "light.hall", access: "control" },
      { kind: "entities", name: "sun.sun", access: "read" },
    ]);
    expect(haRows(def("admin"))).toEqual([
      { kind: "all", name: "", access: "control" },
    ]);
    expect(haRows(def("none"))).toEqual([]);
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
    const d = def(
      "read",
      { entities: ["sun.sun", "light.hall"] },
      [],
      ["weather.get_forecasts"],
    );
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
    const d = def(
      "control",
      { entities: ["light.hall"] },
      ["sun.sun"],
      ["light.turn_on"],
    );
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

  it("gives the same object back for a change with no effect", () => {
    const d = def("control", { entities: ["light.hall"] }, ["sun.sun"]);
    expect(
      setAccess(d, { kind: "entities", name: "light.hall" }, "control"),
    ).toBe(d);
    expect(setAccess(d, { kind: "entities", name: "sun.sun" }, "read")).toBe(d);
    expect(removeTarget(d, { kind: "entities", name: "nothing.here" })).toBe(d);
  });
});
