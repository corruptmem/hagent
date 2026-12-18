import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type {
  ManagedDevice,
  OutputState,
  OutputWrite,
} from "../../api/outputs";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../../test/fakeApi";
import { INV_ID, makeAudit } from "../../test/inspectFixtures";
import type { HaAction } from "../../api/haActions";
import { renderApp } from "../../test/render";
import { attributesText, groupByDevice, isNumeric, targetText } from "./format";

const BASE = `/api/agents/${AGENT_ID}/outputs`;
const SHADOW_INV = "2".repeat(32);

function write(change: Partial<OutputWrite> = {}): OutputWrite {
  return {
    id: 1,
    key: "flow",
    invocation_id: INV_ID,
    written_at: "2026-12-02T10:00:05+00:00",
    value: 21.5,
    shadow: false,
    changed: true,
    ...change,
  };
}

function output(change: Partial<OutputState> = {}): OutputState {
  return {
    id: "o".repeat(32),
    agent_id: AGENT_ID,
    key: "flow",
    name: "Flow target",
    platform: "sensor",
    spec: { key: "flow", name: "Flow target", platform: "sensor", unit: "°C" },
    value: 21.5,
    value_at: "2026-12-02T10:00:05+00:00",
    last_confirmed: "2026-12-02T10:00:05+00:00",
    unique_id: `${AGENT_ID}_output_flow`,
    created_at: "2026-12-01T10:00:00+00:00",
    updated_at: "2026-12-01T10:00:00+00:00",
    required: true,
    stale_after_seconds: 300,
    last_live: write(),
    last_shadow: null,
    mode: "live",
    last: write(),
    changed_at: "2026-12-02T10:00:05+00:00",
    freshness: "fresh",
    entity_id: "sensor.test_agent_flow_target",
    ...change,
  };
}

const ROOM = output({
  key: "room",
  name: "Room",
  spec: { key: "room", name: "Room", platform: "sensor" },
  value: "Hall",
  required: false,
  stale_after_seconds: null,
  last_live: null,
  last: null,
  changed_at: null,
  freshness: "missing",
});

function action(change: Partial<HaAction> = {}): HaAction {
  return { ...makeAudit({ id: 9 }), shadow: false, ...change };
}

const ACTIONS: HaAction[] = [
  action({ id: 11, status: "dry_run", shadow: true }),
  action({ id: 9 }),
];
const REFUSED: HaAction[] = [
  action({
    id: 12,
    decision: "denied",
    status: "denied",
    reason_code: "out_of_scope",
    reason: "light.b is not in the control scope",
  }),
];

const HISTORY: OutputWrite[] = [
  write({ id: 3, value: 22, written_at: "2026-12-02T10:00:05+00:00" }),
  write({
    id: 2,
    value: 21,
    shadow: true,
    invocation_id: SHADOW_INV,
    written_at: "2026-12-02T09:30:00+00:00",
  }),
  write({
    id: 1,
    value: 21,
    changed: false,
    written_at: "2026-12-02T09:00:00+00:00",
  }),
];

function codeAgent() {
  const agent = makeAgent();
  return { ...agent, definition: { ...agent.definition, kind: "code" } };
}

function device(key: string, name: string, area?: string): ManagedDevice {
  return {
    id: key.repeat(32).slice(0, 32),
    key,
    name,
    spec: { key, name, ...(area ? { suggested_area: area } : {}) },
    identifier: `${AGENT_ID}_device_${key}`,
  };
}

function reply(items: OutputState[], devices: ManagedDevice[] = []) {
  return (call: Call) => {
    const [path, search = ""] = call.path.split("?");
    const ok = (body: unknown) => ({ status: 200, body });
    if (path === `/api/agents/${AGENT_ID}`) return ok(codeAgent());
    if (path === BASE) return ok({ items, devices });
    if (path === `${BASE}/flow/history`) {
      const before = new URLSearchParams(search).get("before");
      return before
        ? ok({ items: [write({ id: 0, value: 19 })], next_before: null })
        : ok({ items: HISTORY, next_before: 1 });
    }
    if (path === "/api/inspect/audit") {
      const denied = new URLSearchParams(search).get("decision") === "denied";
      return ok({ entries: denied ? REFUSED : ACTIONS });
    }
    return undefined;
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Outputs tab", () => {
  it("lists each output with its type, required kinds, value, write and state", async () => {
    const api = fakeApi(reply([output(), ROOM]));
    renderApp(`/agents/${AGENT_ID}/chat?view=outputs`);
    const table = await screen.findByRole("table", { name: "Outputs" });
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(3);
    const flow = rows[1];
    if (!flow) throw new Error("no row");
    expect(flow).toHaveTextContent("Flow target");
    expect(flow).toHaveTextContent("sensor · °C");
    expect(flow).toHaveTextContent("within 5 min");
    expect(flow).toHaveTextContent("21.5 °C");
    expect(flow).toHaveTextContent("fresh");
    expect(flow).toHaveTextContent("sensor.test_agent_flow_target");
    // A code agent shows live or shadow for each output.
    expect(flow).toHaveTextContent("live");
    expect(within(flow).getByRole("link", { name: /2026/ })).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/${INV_ID}`,
    );
    const room = rows[2];
    if (!room) throw new Error("no row");
    expect(room).toHaveTextContent("never");
    expect(room).toHaveTextContent("missing");
    expect(within(room).getAllByRole("cell")[2]).toHaveTextContent("no");
    // No raw JSON by default.
    expect(screen.queryByText(/"unit"/)).toBeNull();
    // The other HA actions: the audit view without output writes.
    expect(
      api.calls.some(
        (c) =>
          c.path.startsWith("/api/inspect/audit") &&
          c.path.includes("view=actions") &&
          c.path.includes(`agent_id=${AGENT_ID}`),
      ),
    ).toBe(true);
    const actions = await screen.findByRole("list", {
      name: "Other HA actions",
    });
    expect(actions).toHaveTextContent("Call service");
    expect(actions).toHaveTextContent("light.turn_on");
    expect(actions).toHaveTextContent("ok");
    // A would-be write of shadow mode has a mark.
    expect(within(actions).getAllByRole("listitem")[0]).toHaveTextContent(
      "shadow",
    );
    // The request opens on request; it shows no JSON by default.
    expect(within(actions).getAllByText("Request")[0]).toBeInTheDocument();
    expect(within(actions).getAllByRole("button", { name: "Show raw" })[0]);
    // The refused attempts: their own closed group, with the reason.
    expect(
      api.calls.some(
        (c) =>
          c.path.includes("view=actions") && c.path.includes("decision=denied"),
      ),
    ).toBe(true);
    const refused = await screen.findByText("Refused (1)");
    const group = refused.closest("details");
    if (!group) throw new Error("no group");
    expect(group).not.toHaveAttribute("open");
    expect(group).toHaveTextContent("light.b is not in the control scope");
    expect(actions).not.toHaveTextContent("not in the control scope");
  });

  it("shows the shadow write of a shadow agent, not the HA value", async () => {
    const shadowWrite = write({
      value: "idle",
      shadow: true,
      invocation_id: SHADOW_INV,
      written_at: "2026-12-02T00:28:22+00:00",
    });
    fakeApi(
      reply([
        output({
          spec: { key: "flow", platform: "sensor" },
          mode: "shadow",
          last_live: write({ value: null }),
          last_shadow: shadowWrite,
          last: shadowWrite,
        }),
      ]),
    );
    renderApp(`/agents/${AGENT_ID}/chat?view=outputs`);
    const table = await screen.findByRole("table", { name: "Outputs" });
    const row = within(table).getAllByRole("row")[1];
    if (!row) throw new Error("no row");
    expect(row).toHaveTextContent("idle");
    expect(row).toHaveTextContent("shadow");
    expect(row).not.toHaveTextContent("unknown");
    expect(within(row).getByRole("link", { name: /2026/ })).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/${SHADOW_INV}`,
    );
  });

  it("shows only the age of an old output that is not required", async () => {
    const now = Date.now();
    const written = new Date(now - 2 * 3600 * 1000).toISOString();
    const last = write({ written_at: written });
    fakeApi(
      reply([
        output({
          required: false,
          stale_after_seconds: null,
          freshness: null,
          last_live: last,
          last,
          changed_at: new Date(now - 8 * 3600 * 1000).toISOString(),
        }),
      ]),
    );
    renderApp(`/agents/${AGENT_ID}/chat?view=outputs`);
    const table = await screen.findByRole("table", { name: "Outputs" });
    const row = within(table).getAllByRole("row")[1];
    if (!row) throw new Error("no row");
    expect(row).toHaveTextContent(/unchanged for 8 h, last written/);
    expect(row).not.toHaveTextContent("fresh");
    expect(row).not.toHaveTextContent("stale");
  });

  it("opens the history with a chart, invocation links and shadow marks", async () => {
    const api = fakeApi(
      reply([output({ last_shadow: write({ shadow: true }) })]),
    );
    const { router } = renderApp(`/agents/${AGENT_ID}/chat?view=outputs`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Flow target" }),
    );
    await waitFor(() => {
      expect(router.state.location.search).toEqual({
        view: "outputs",
        output: "flow",
      });
    });
    const history = await screen.findByRole("region", {
      name: "History of Flow target",
    });
    expect(
      await within(history).findByRole("img", { name: /3 points/ }),
    ).toBeInTheDocument();
    // Both series: a legend names them.
    expect(history).toHaveTextContent("Live");
    expect(history).toHaveTextContent("Shadow");
    const list = within(history).getByRole("list", { name: "Writes" });
    const items = within(list).getAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(items[1]).toHaveTextContent("shadow");
    expect(within(items[1] as HTMLElement).getByRole("link")).toHaveAttribute(
      "href",
      `/agents/${AGENT_ID}/invocations/${SHADOW_INV}`,
    );
    expect(items[2]).toHaveTextContent("same value");
    // The next page.
    await userEvent.click(
      within(history).getByRole("button", { name: "Load older writes" }),
    );
    await waitFor(() => {
      expect(within(list).getAllByRole("listitem")).toHaveLength(4);
    });
    expect(api.calls.some((c) => c.path.includes("before=1"))).toBe(true);
    await userEvent.click(
      within(history).getByRole("button", { name: "Close" }),
    );
    await waitFor(() => {
      expect(router.state.location.search).toEqual({ view: "outputs" });
    });
  });

  it("shows a list and no chart for an output that is not numeric", async () => {
    fakeApi(reply([output({ spec: { key: "flow", platform: "sensor" } })]));
    renderApp(`/agents/${AGENT_ID}/chat?view=outputs&output=flow`);
    const history = await screen.findByRole("region", {
      name: "History of Flow target",
    });
    await within(history).findByRole("list", { name: "Writes" });
    expect(within(history).queryByRole("img")).toBeNull();
  });

  it("shows the attributes of the value and of each write", async () => {
    const last = write({ attributes: { source: "survey", confidence: 0.8 } });
    fakeApi(
      reply([
        output({
          spec: { key: "flow", platform: "sensor" },
          attributes: { source: "survey", confidence: 0.8 },
          last,
          last_live: last,
        }),
      ]),
    );
    renderApp(`/agents/${AGENT_ID}/chat?view=outputs&output=flow`);
    const table = await screen.findByRole("table", { name: "Outputs" });
    expect(within(table).getByLabelText("Attributes")).toHaveTextContent(
      "confidence: 0.8 · source: survey",
    );
    const history = await screen.findByRole("region", {
      name: "History of Flow target",
    });
    await within(history).findByRole("list", { name: "Writes" });
    expect(within(history).queryAllByLabelText("Attributes")).toHaveLength(0);
  });

  it("shows the attributes of a write in the history", async () => {
    const calls = reply([
      output({ spec: { key: "flow", platform: "sensor" } }),
    ]);
    fakeApi((call: Call) => {
      if (call.path.startsWith(`${BASE}/flow/history`))
        return {
          status: 200,
          body: {
            items: [write({ id: 5, attributes: { source: "model" } })],
            next_before: null,
          },
        };
      return calls(call);
    });
    renderApp(`/agents/${AGENT_ID}/chat?view=outputs&output=flow`);
    const history = await screen.findByRole("region", {
      name: "History of Flow target",
    });
    const writes = await within(history).findByRole("list", { name: "Writes" });
    expect(within(writes).getByLabelText("Attributes")).toHaveTextContent(
      "source: model",
    );
  });

  it("shows cards at phone width", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query === "(max-width: 720px)",
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }));
    fakeApi(
      reply([
        output({ freshness: "stale" }),
        output({
          key: "room",
          name: "Room",
          required: false,
          stale_after_seconds: null,
          freshness: null,
          changed_at: new Date(Date.now() - 3 * 3600 * 1000).toISOString(),
        }),
      ]),
    );
    renderApp(`/agents/${AGENT_ID}/chat?view=outputs`);
    const cards = await screen.findByRole("list", { name: "Outputs" });
    expect(cards).toHaveTextContent("Flow target");
    expect(cards).toHaveTextContent("stale");
    const room = within(cards).getAllByRole("listitem")[1];
    expect(room).toHaveTextContent(/unchanged for 3 h/);
    expect(room).not.toHaveTextContent("fresh");
    expect(screen.queryByRole("table", { name: "Outputs" })).toBeNull();
  });

  it("groups the outputs by device when the agent has devices", async () => {
    const onBed = output({
      key: "bed_temp",
      name: "Temperature",
      spec: {
        key: "bed_temp",
        name: "Temperature",
        platform: "sensor",
        device: "bed",
      },
    });
    fakeApi(
      reply(
        [output(), onBed],
        [device("bed", "Bedroom", "bedroom"), device("hall", "Hall")],
      ),
    );
    renderApp(`/agents/${AGENT_ID}/chat?view=outputs`);
    const bed = await screen.findByRole("region", { name: "Bedroom" });
    expect(bed).toHaveTextContent("suggested area bedroom");
    expect(
      within(bed).getByRole("table", { name: "Outputs on Bedroom" }),
    ).toHaveTextContent("Temperature");
    expect(bed).not.toHaveTextContent("Flow target");
    const own = screen.getByRole("region", { name: "Agent device" });
    expect(own).toHaveTextContent("Flow target");
    const hall = screen.getByRole("region", { name: "Hall" });
    expect(hall).toHaveTextContent("No outputs.");
  });

  it("sends the old Changes to HA tab to Outputs", async () => {
    fakeApi(reply([output()]));
    const { router } = renderApp(`/agents/${AGENT_ID}/changes`);
    await screen.findByRole("table", { name: "Outputs" });
    expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
    expect(router.state.location.search).toEqual({ view: "outputs" });
  });
});

describe("isNumeric", () => {
  it("puts an output with an unknown device on the agent device", () => {
    const stray = output({
      key: "x",
      spec: { key: "x", name: "X", platform: "sensor", device: "gone" },
    });
    expect(groupByDevice([output()], [])).toEqual([
      { device: null, items: [output()] },
    ]);
    const groups = groupByDevice([stray], [device("b", "B"), device("a", "A")]);
    expect(groups.map((g) => g.device?.key ?? null)).toEqual([null, "a", "b"]);
    expect(groups[0]?.items).toEqual([stray]);
  });

  it("takes the decision from the spec", () => {
    expect(isNumeric(output())).toBe(true);
    expect(
      isNumeric(
        output({ spec: { platform: "sensor", state_class: "measurement" } }),
      ),
    ).toBe(true);
    expect(isNumeric(output({ spec: { platform: "sensor" } }))).toBe(false);
    expect(
      isNumeric(
        output({ spec: { platform: "sensor", unit: "x", options: ["a"] } }),
      ),
    ).toBe(false);
    expect(isNumeric(output({ platform: "binary_sensor" }))).toBe(false);
  });
});

describe("attributesText", () => {
  it("lists the attributes by name, and nothing for none", () => {
    expect(attributesText(undefined)).toBe("");
    expect(attributesText({})).toBe("");
    expect(attributesText({ b: true, a: null, c: "x" })).toBe(
      "a: null · b: true · c: x",
    );
  });

  it("shows lists and objects as short JSON (TASK-253)", () => {
    expect(
      attributesText({ rooms: ["hall", { n: 2 }], model: { a: [1, null] } }),
    ).toBe('model: {"a":[1,null]} · rooms: ["hall",{"n":2}]');
    const long = attributesText({
      list: Array.from({ length: 50 }, (_, i) => i),
    });
    expect(long.length).toBe("list: ".length + 80);
    expect(long.endsWith("…")).toBe(true);
  });
});

describe("targetText", () => {
  it("names the service and the entities, or the action and the ID", () => {
    expect(
      targetText({
        domain: "light",
        service: "turn_on",
        target: { entity_id: ["light.a", "light.b"] },
      }),
    ).toBe("light.turn_on · light.a, light.b");
    expect(targetText({ action: "update", id: "evening" })).toBe(
      "update · evening",
    );
    expect(targetText(null)).toBe("");
  });
});
