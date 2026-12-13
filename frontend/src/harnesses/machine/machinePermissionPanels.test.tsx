/**
 * TASK-210.28: the /permissions, /subscriptions and /outputs panels of a
 * machine agent.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MachineSubscription } from "../../api/machinePermissions";
import type { ManagedDevice, OutputState } from "../../api/outputs";
import type { Agent, AgentDefinition } from "../../api/types";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { cronText } from "./subscriptionText";

const BASE = `/api/agents/${AGENT_ID}`;
const fault = (status: number, code: string) => ({
  status,
  body: { error: { code, message: `fault ${code}` } },
});
const PEER = "d".repeat(32);
Element.prototype.scrollIntoView = () => undefined;

const EMPTY = {
  all: false,
  entities: [],
  devices: [],
  areas: [],
  floors: [],
  labels: [],
  domains: [],
};

function machine(change: Partial<AgentDefinition> = {}): Agent {
  const agent = makeAgent();
  return {
    ...agent,
    definition: {
      ...agent.definition,
      kind: "machine",
      machine: { notify_critical: false, egress: ["github.com:443"] },
      tools: {
        ...agent.definition.tools,
        ha: {
          level: "control",
          scope: { ...EMPTY, entities: ["light.hall"] },
          services: [],
        },
      },
      inputs: { entities: ["sun.sun"], devices: [] },
      peers: { ...agent.definition.peers, send_to: [], accept_from: [] },
      ...change,
    },
  };
}

/** The fake API. A save of the agent gives the saved definition back with
 * the next version. */
function app(agent: Agent, bodies: Record<string, unknown> = {}) {
  let current = agent;
  const found: Record<string, unknown> = {
    [`${BASE}/machine/chat`]: {
      agent_id: AGENT_ID,
      next_cursor: null,
      entries: [],
    },
    [`${BASE}/machine/requests`]: { requests: [] },
    [`${BASE}/machine/problems`]: { problems: [], waiting: 0 },
    [`${BASE}/machine/options`]: { options: [], version: 0 },
    [`${BASE}/pins`]: { agent_id: AGENT_ID, pins: [] },
    "/api/agents": {
      agents: [
        { ...agent, definition: undefined },
        { ...agent, id: PEER, name: "Heating", definition: undefined },
      ],
    },
    "/api/settings": {
      keys: {},
      settings: { "machine.allowed_models": ["openai/*"] },
      defaults: {},
      scopes: [],
      built_in_decision_models: [],
    },
    "/api/ha/catalog": {
      stale: false,
      entities: [
        {
          entity_id: "lock.front_door",
          name: "Front door",
          domain: "lock",
          state: "locked",
          device_id: null,
          area_id: null,
          labels: [],
          disabled: false,
        },
      ],
      devices: [],
      areas: [],
      floors: [],
      labels: [],
      domains: ["light", "lock"],
      services: [],
    },
    ...bodies,
  };
  const api = fakeApi((call: Call) => {
    const [path = ""] = call.path.split("?");
    if (call.method === "PUT" && path === BASE) {
      const body = call.body as {
        definition: AgentDefinition;
        base_version: number;
      };
      // The app refuses a save from an old version.
      if (body.base_version !== current.version)
        return fault(409, "version_conflict");
      current = {
        ...current,
        definition: body.definition,
        version: current.version + 1,
      };
      return { status: 200, body: current };
    }
    if (call.method !== "GET") return { status: 200, body: {} };
    if (path === BASE) return { status: 200, body: current };
    const body = found[path];
    return body === undefined ? undefined : { status: 200, body };
  });
  const saves = () =>
    api.calls
      .filter((c) => c.method === "PUT" && c.path === BASE)
      .map(
        (c) => c.body as { definition: AgentDefinition; base_version: number },
      );
  /** A change in another tab: the next read gives it. */
  const elsewhere = (change: (d: AgentDefinition) => AgentDefinition) => {
    current = {
      ...current,
      definition: change(current.definition),
      version: current.version + 1,
    };
  };
  return { ...api, saves, elsewhere };
}

const open = async (view: string, name: string) => {
  renderApp(`/agents/${AGENT_ID}/chat?view=${view}`);
  const panel = await screen.findByRole("dialog", { name });
  return within(panel);
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("/permissions (TASK-210.28)", () => {
  it("switches an entity to Control with one save of the definition", async () => {
    const { saves } = app(machine());
    const panel = await open("permissions", "Permissions");
    const sun = within(
      await panel.findByRole("group", { name: "Access to sun.sun" }),
    );
    expect(sun.getByRole("button", { name: "Read" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await userEvent.click(sun.getByRole("button", { name: "Control" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    const [save] = saves();
    expect(save?.base_version).toBe(2);
    expect(save?.definition.tools.ha.scope.entities).toEqual([
      "light.hall",
      "sun.sun",
    ]);
    expect(save?.definition.inputs.entities).toEqual([]);
    // The other fields stay.
    expect(save?.definition.machine.egress).toEqual(["github.com:443"]);
  });

  it("shows why a change would give too much, and saves nothing", async () => {
    const { saves } = app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: {
            level: "read",
            scope: { ...EMPTY, entities: ["sun.sun"], domains: ["person"] },
            services: [],
          },
        },
        inputs: { entities: [], devices: [] },
      }),
    );
    const panel = await open("permissions", "Permissions");
    const sun = within(
      await panel.findByRole("group", { name: "Access to sun.sun" }),
    );
    await userEvent.click(sun.getByRole("button", { name: "Control" }));
    expect(await panel.findByRole("alert")).toHaveTextContent(
      "Control of sun.sun would also give Control of person",
    );
    expect(saves()).toEqual([]);
  });

  it("adds an entity with Read, and removes one", async () => {
    const { saves } = app(machine());
    const panel = await open("permissions", "Permissions");
    await userEvent.click(
      await panel.findByRole("button", { name: /Add an entity or domain/ }),
    );
    await userEvent.type(
      panel.getByRole("combobox", { name: "Entity ID or domain" }),
      "lock.front_door",
    );
    await userEvent.click(panel.getByRole("button", { name: "Add" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.inputs.entities).toEqual([
      "sun.sun",
      "lock.front_door",
    ]);
    await userEvent.click(
      await panel.findByRole("button", { name: "Remove sun.sun" }),
    );
    await waitFor(() => {
      expect(saves()).toHaveLength(2);
    });
    expect(saves()[1]?.definition.inputs.entities).toEqual(["lock.front_door"]);
    expect(saves()[1]?.base_version).toBe(3);
  });

  it("adds all entities with Read as one save (TASK-246)", async () => {
    const { saves } = app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: { level: "none", scope: EMPTY, services: [] },
        },
        inputs: { entities: [], devices: [] },
      }),
    );
    const panel = await open("permissions", "Permissions");
    expect(
      await panel.findByText("The agent cannot read Home Assistant."),
    ).toBeInTheDocument();
    await userEvent.click(
      panel.getByRole("button", { name: /Add an entity or domain/ }),
    );
    await userEvent.click(
      panel.getByRole("checkbox", { name: "All entities" }),
    );
    // The name field goes: all entities need no name.
    expect(
      panel.queryByRole("combobox", { name: "Entity ID or domain" }),
    ).toBeNull();
    await userEvent.click(panel.getByRole("button", { name: "Add" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.ha).toEqual({
      level: "read",
      scope: { ...EMPTY, all: true },
      services: [],
    });
    expect(
      await panel.findByRole("button", { name: "Remove All entities" }),
    ).toBeInTheDocument();
    // The form has no All entities choice now.
    await userEvent.click(
      panel.getByRole("button", { name: /Add an entity or domain/ }),
    );
    expect(panel.queryByRole("checkbox", { name: "All entities" })).toBeNull();
  });

  it("adds all entities with Control as one save (TASK-246)", async () => {
    const { saves } = app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: {
            level: "read",
            scope: { ...EMPTY, entities: ["sun.sun"] },
            services: [],
          },
        },
        inputs: { entities: [], devices: [] },
      }),
    );
    const panel = await open("permissions", "Permissions");
    await userEvent.click(
      await panel.findByRole("button", { name: /Add an entity or domain/ }),
    );
    await userEvent.click(
      panel.getByRole("checkbox", { name: "All entities" }),
    );
    const access = within(panel.getByRole("group", { name: "Access" }));
    await userEvent.click(access.getByRole("button", { name: "Control" }));
    await userEvent.click(panel.getByRole("button", { name: "Add" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.ha).toEqual({
      level: "control",
      scope: { ...EMPTY, all: true },
      services: [],
    });
  });

  it("asks before it removes all entities or the last target (TASK-246)", async () => {
    const { saves } = app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: {
            level: "control",
            scope: { ...EMPTY, all: true },
            services: [],
          },
        },
        inputs: { entities: [], devices: [] },
      }),
    );
    const panel = await open("permissions", "Permissions");
    await userEvent.click(
      await panel.findByRole("button", { name: "Remove All entities" }),
    );
    let ask = await screen.findByRole("dialog", {
      name: "Remove All entities?",
    });
    expect(ask).toHaveTextContent("The agent loses all Home Assistant access");
    // Cancel saves nothing.
    await userEvent.click(within(ask).getByRole("button", { name: "Cancel" }));
    expect(
      screen.queryByRole("dialog", { name: "Remove All entities?" }),
    ).toBeNull();
    expect(saves()).toEqual([]);
    await userEvent.click(
      panel.getByRole("button", { name: "Remove All entities" }),
    );
    ask = await screen.findByRole("dialog", { name: "Remove All entities?" });
    await userEvent.click(within(ask).getByRole("button", { name: "Remove" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.ha).toEqual({
      level: "none",
      scope: EMPTY,
      services: [],
    });
  });

  it("asks before it removes the last entity target (TASK-246)", async () => {
    const { saves } = app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: {
            level: "read",
            scope: { ...EMPTY, entities: ["sun.sun"] },
            services: [],
          },
        },
        inputs: { entities: [], devices: [] },
      }),
    );
    const panel = await open("permissions", "Permissions");
    await userEvent.click(
      await panel.findByRole("button", { name: "Remove sun.sun" }),
    );
    const ask = await screen.findByRole("dialog", { name: "Remove sun.sun?" });
    expect(ask).toHaveTextContent("The agent loses all Home Assistant access");
    await userEvent.click(within(ask).getByRole("button", { name: "Remove" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.ha.level).toBe("none");
  });

  it("allows and removes a host", async () => {
    const { saves } = app(machine());
    const panel = await open("permissions", "Permissions");
    await userEvent.click(
      await panel.findByRole("button", { name: "Remove github.com:443" }),
    );
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.machine.egress).toEqual([]);
    expect(
      await panel.findByText("The machine can reach no host."),
    ).toBeVisible();
    await userEvent.click(panel.getByRole("button", { name: /Allow a host/ }));
    await userEvent.type(
      panel.getByRole("textbox", { name: "Host and port" }),
      "pypi.org:443",
    );
    await userEvent.click(panel.getByRole("button", { name: "Allow" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(2);
    });
    expect(saves()[1]?.definition.machine.egress).toEqual(["pypi.org:443"]);
  });

  it("shows the allowed models of the type with no edit, and edits peers", async () => {
    const { saves } = app(machine());
    const panel = await open("permissions", "Permissions");
    const models = within(
      await panel.findByRole("generic", { name: "Allowed models" }),
    );
    expect(models.getByText("openai/*")).toBeVisible();
    expect(
      panel.getByRole("link", { name: "Machine agent settings" }),
    ).toHaveAttribute("href", "/settings/machine/models");
    await userEvent.click(
      panel.getByRole("button", { name: "Edit accepts from" }),
    );
    await userEvent.click(
      await panel.findByRole("checkbox", { name: "Heating" }),
    );
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.peers.accept_from).toEqual([PEER]);
    expect(saves()[0]?.definition.peers.send_to).toEqual([]);
  });

  it("applies a peer edit to the newest list, and removes a deleted agent (I1, N2)", async () => {
    const lights = "e".repeat(32);
    const gone = "f".repeat(32);
    const agent = machine({
      peers: {
        ...makeAgent().definition.peers,
        send_to: [],
        accept_from: [PEER, gone],
      },
    });
    const { saves, elsewhere } = app(agent, {
      "/api/agents": {
        agents: [
          { ...agent, definition: undefined },
          { ...agent, id: PEER, name: "Heating", definition: undefined },
          { ...agent, id: lights, name: "Lights", definition: undefined },
        ],
      },
    });
    const panel = await open("permissions", "Permissions");
    await userEvent.click(
      await panel.findByRole("button", { name: "Edit accepts from" }),
    );
    expect(
      await panel.findByRole("checkbox", { name: "Heating" }),
    ).toBeChecked();
    const deleted = panel.getByRole("checkbox", { name: `${gone} (deleted)` });
    expect(deleted).toBeChecked();
    // Another tab removes Heating while this edit is open.
    elsewhere((d) => ({ ...d, peers: { ...d.peers, accept_from: [gone] } }));
    await userEvent.click(deleted);
    await userEvent.click(panel.getByRole("checkbox", { name: "Lights" }));
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    // The first save names the old version and gets 409. The retry reads
    // the newest list.
    await waitFor(() => {
      expect(saves()).toHaveLength(2);
    });
    // Heating stays removed, the deleted ID goes, Lights comes.
    expect(saves()[1]?.definition.peers.accept_from).toEqual([lights]);
  });

  it("shows Control of an output and the services limit with no switch", async () => {
    app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: {
            level: "control",
            scope: { ...EMPTY, domains: ["lock"] },
            services: ["lock.lock"],
          },
        },
        inputs: { entities: [], devices: [] },
        outputs: ["switch.heater"],
      }),
    );
    const panel = await open("permissions", "Permissions");
    const rows = within(
      await panel.findByRole("list", { name: "Home Assistant" }),
    ).getAllByRole("listitem");
    const [lock, heater] = rows;
    if (!lock || !heater) throw new Error("two rows expected");
    expect(lock).toHaveTextContent("Control: lock.lock only");
    expect(heater).toHaveTextContent("Control (output)");
    expect(heater).toHaveTextContent("switch.heater");
    expect(within(heater).queryByRole("button")).toBeNull();
  });

  it("keeps the HA edits off until the catalogue answers (I1)", async () => {
    app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: {
            level: "control",
            scope: { ...EMPTY, devices: ["dev1"], entities: ["light.porch"] },
            services: [],
          },
        },
      }),
    );
    // The catalogue does not answer.
    const inner = globalThis.fetch;
    vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) =>
      String(input instanceof Request ? input.url : input).includes(
        "/api/ha/catalog",
      )
        ? new Promise<Response>(() => undefined)
        : inner(input, init),
    );
    const panel = await open("permissions", "Permissions");
    expect(
      await panel.findByText(/Loading the Home Assistant registry/),
    ).toBeVisible();
    const access = panel.getByRole("group", { name: "Access to light.porch" });
    for (const button of within(access).getAllByRole("button"))
      expect(button).toBeDisabled();
    expect(
      panel.queryByRole("button", { name: "Remove light.porch" }),
    ).toBeNull();
    expect(
      panel.queryByRole("button", { name: /Add an entity or domain/ }),
    ).toBeNull();
  });

  it("keeps the HA edits off with a stale or a failed catalogue (I1, N2)", async () => {
    const grouped = machine({
      tools: {
        ...makeAgent().definition.tools,
        ha: {
          level: "control",
          scope: { ...EMPTY, labels: ["night"], entities: ["light.porch"] },
          services: [],
        },
      },
    });
    const stale = {
      stale: true,
      entities: [],
      devices: [],
      areas: [],
      floors: [],
      labels: [],
      domains: [],
      services: [],
    };
    app(grouped, { "/api/ha/catalog": stale });
    const panel = await open("permissions", "Permissions");
    expect(
      await panel.findByText(/registry of the app is not current/),
    ).toBeVisible();
    expect(
      panel.queryByRole("button", { name: "Remove light.porch" }),
    ).toBeNull();
  });

  it("shows the catalogue error and keeps the HA edits off (I1)", async () => {
    app(
      machine({
        inputs: { entities: ["sun.sun"], devices: ["dev1"] },
      }),
    );
    const inner = globalThis.fetch;
    vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) =>
      String(input instanceof Request ? input.url : input).includes(
        "/api/ha/catalog",
      )
        ? Promise.resolve(
            new Response(
              JSON.stringify({
                error: { code: "ha_unavailable", message: "HA is offline" },
              }),
              { status: 503, headers: { "Content-Type": "application/json" } },
            ),
          )
        : inner(input, init),
    );
    const panel = await open("permissions", "Permissions");
    expect(
      await panel.findByText(/cannot read the Home Assistant registry/),
    ).toBeVisible();
    expect(
      panel.queryByRole("button", { name: "Remove light.hall" }),
    ).toBeNull();
  });

  it("changes nothing at the level admin", async () => {
    app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: { level: "admin", scope: EMPTY, services: [] },
        },
      }),
    );
    const panel = await open("permissions", "Permissions");
    expect(await panel.findByText("All entities")).toBeVisible();
    expect(
      panel.queryByRole("button", { name: /Add an entity/ }),
    ).not.toBeInTheDocument();
    expect(
      panel.queryByRole("button", { name: "Remove All entities" }),
    ).not.toBeInTheDocument();
  });
});

const sub = (
  id: string,
  change: Partial<MachineSubscription> = {},
): MachineSubscription => ({
  id,
  enabled: true,
  trigger: {
    id,
    item_id: id,
    type: "event",
    deliver: "code",
    entity_ids: ["binary_sensor.front_door"],
  },
  last_at: new Date(Date.now() - 3_600_000).toISOString(),
  count_24h: 3,
  next_due_at: null,
  ...change,
});

describe("/subscriptions (TASK-210.28)", () => {
  it("shows each trigger and pauses one", async () => {
    const { calls } = app(machine(), {
      [`${BASE}/machine/subscriptions`]: {
        items: [
          sub("door"),
          sub("daily", {
            enabled: false,
            trigger: {
              id: "daily",
              item_id: "daily",
              type: "time",
              deliver: "code",
              every_seconds: 3600,
            },
            count_24h: 0,
          }),
        ],
      },
    });
    const panel = await open("subscriptions", "Subscriptions");
    const rows = within(
      await panel.findByRole("list", { name: "Subscriptions" }),
    ).getAllByRole("listitem");
    expect(rows[0]).toHaveTextContent(
      /Home Assistant state.*binary_sensor\.front_door changes.*last .* · 3 in 24 h/,
    );
    expect(rows[1]).toHaveTextContent(/Schedule.*every 1 h.*Paused/);
    const door = within(rows[0] as HTMLElement).getByRole("switch");
    expect(door).toBeChecked();
    await userEvent.click(door);
    await waitFor(() => {
      expect(
        calls.find(
          (c) =>
            c.method === "PUT" &&
            c.path === `${BASE}/machine/subscriptions/door/enabled`,
        )?.body,
      ).toEqual({ enabled: false });
    });
  });

  it("says why a trigger got no event, and what to do (TASK-233)", async () => {
    const denied = (detail: string, entity: string | null) => ({
      event_type: entity ? "state_changed" : "test_event",
      entity_id: entity,
      origin: "external",
      received_at: new Date(Date.now() - 60_000).toISOString(),
      outcome: "denied",
      detail,
      invocation_id: null,
    });
    app(machine(), {
      [`${BASE}/machine/subscriptions`]: {
        items: [
          sub("ha", {
            last_event: denied("ha_refused: not allowed\u202e for you", null),
          }),
          sub("scope", {
            last_event: denied("out_of_scope", "light.test_lamp"),
          }),
          sub("registry", {
            last_event: denied("registry_unavailable", "light.test_lamp"),
          }),
          // A paused trigger gets no event: no old reason shows.
          sub("off", {
            enabled: false,
            last_event: denied("out_of_scope", "light.test_lamp"),
          }),
        ],
      },
    });
    const panel = await open("subscriptions", "Subscriptions");
    const [ha, scope, registry, off] = within(
      await panel.findByRole("list", { name: "Subscriptions" }),
    ).getAllByRole("listitem");
    expect(ha).toHaveTextContent(
      "Home Assistant refused the event type test_event",
    );
    expect(ha).toHaveTextContent("Reason: not allowed⟨U+202E⟩ for you");
    expect(ha).toHaveTextContent("Ask the agent to use another event type.");
    expect(scope).toHaveTextContent(
      "The scope of the agent does not permit this event (light.test_lamp)",
    );
    expect(scope).toHaveTextContent("Give the agent more Home Assistant scope");
    expect(registry).toHaveTextContent("The app could not check the scope");
    expect(off).not.toHaveTextContent("scope");
  });

  it("reads a simple cron text", () => {
    expect(cronText("0 6 * * *")).toBe("Every day at 06:00");
    expect(cronText("15 * * * *")).toBe("Every hour at :15");
    expect(cronText("0 6 * * 1-5")).toBe("cron 0 6 * * 1-5");
  });

  it("shows peer messages and webhooks as status rows (TASK-210.44)", async () => {
    const now = new Date(Date.now() - 120_000).toISOString();
    app(machine(), {
      [`${BASE}/machine/subscriptions`]: {
        items: [],
        peer_delivery: "a2a",
        peers: [
          {
            agent_id: PEER,
            name: "Heating",
            kind: "pipeline",
            state: "ok",
            last_at: now,
            count_24h: 2,
          },
          {
            agent_id: "e".repeat(32),
            name: "Lights",
            kind: "machine",
            state: "peer_not_allowed",
            last_at: null,
            count_24h: 0,
          },
          {
            agent_id: "f".repeat(32),
            name: null,
            kind: null,
            state: "peer_not_found",
            last_at: null,
            count_24h: 0,
          },
        ],
        webhooks: [
          {
            name: "door",
            title: "Door bell",
            methods: ["POST"],
            path: "/in",
            state: "active",
            last_at: null,
            count_24h: 0,
          },
          {
            name: "cam",
            title: null,
            methods: ["GET", "POST"],
            path: "/",
            state: "waiting_opt_in",
            last_at: null,
            count_24h: 0,
          },
        ],
      },
    });
    const panel = await open("subscriptions", "Subscriptions");
    const [heating, lights, gone] = within(
      await panel.findByRole("list", { name: "Peer messages" }),
    ).getAllByRole("listitem");
    expect(heating).toHaveTextContent(
      /Peer message · A2A on the a2a port.*Heating.*last .* · 2 in 24 h/,
    );
    expect(lights).toHaveTextContent(
      "Cannot send: its send list does not name this agent",
    );
    expect(gone).toHaveTextContent(/Deleted agent.*no longer exists/);
    const [door, cam] = within(
      panel.getByRole("list", { name: "Webhooks" }),
    ).getAllByRole("listitem");
    expect(door).toHaveTextContent(
      /Webhook · POST \/in.*Door bell.*none in 24 h/,
    );
    expect(cam).toHaveTextContent(/GET, POST.*cam.*Waits for your opt-in/);
    // Status rows: no switch.
    expect(within(door as HTMLElement).queryByRole("switch")).toBeNull();
    expect(panel.getByText(/No trigger wakes this agent/)).toBeVisible();
  });

  it("says when no trigger wakes the agent", async () => {
    app(machine(), { [`${BASE}/machine/subscriptions`]: { items: [] } });
    const panel = await open("subscriptions", "Subscriptions");
    expect(await panel.findByText(/No trigger wakes this agent/)).toBeVisible();
  });
});

function output(
  key: string,
  device: string | null,
  value: string | number | boolean,
): OutputState {
  const at = new Date(Date.now() - 600_000).toISOString();
  const write = {
    id: 1,
    key,
    invocation_id: null,
    written_at: at,
    value,
    shadow: false,
    changed: true,
  };
  return {
    id: key,
    agent_id: AGENT_ID,
    key,
    name: `Name ${key}`,
    platform: "sensor",
    spec: device ? { device } : {},
    value,
    value_at: at,
    last_confirmed: at,
    unique_id: key,
    created_at: at,
    updated_at: at,
    required: false,
    stale_after_seconds: null,
    last_live: write,
    last_shadow: null,
    mode: "live",
    last: write,
    changed_at: at,
    freshness: null,
    entity_id: `sensor.watch_${key}`,
  };
}

const device = (key: string, name: string): ManagedDevice => ({
  id: key,
  key,
  name,
  spec: { key, name, suggested_area: "Hall" },
  identifier: `x_device_${key}`,
});

describe("/outputs (TASK-210.28)", () => {
  it("groups the outputs by device, then the entities with no device", async () => {
    app(machine({ outputs: ["lock.front_door"] }), {
      [`${BASE}/outputs`]: {
        items: [
          output("people", "presence", 2),
          output("someone", "presence", true),
          output("elevation", null, 14.2),
          output("pressure", "boiler", 1.4),
          // A device that the list lacks: the output has no device.
          output("lost", "gone", "x"),
        ],
        devices: [device("presence", "Presence"), device("boiler", "Boiler")],
      },
    });
    const panel = await open("outputs", "Outputs");
    const presence = within(
      await panel.findByRole("region", { name: "Presence" }),
    );
    expect(presence.getByText("Device · Hall · 2 entities")).toBeVisible();
    // TASK-245: each section is collapsed at first.
    expect(presence.getByText("sensor.watch_people")).not.toBeVisible();
    for (const name of ["Presence", "Boiler", "Entities without a device"])
      await userEvent.click(
        within(panel.getByRole("region", { name })).getByText(name, {
          selector: ".machine-output-section-name",
        }),
      );
    expect(
      presence.getAllByRole("button").map((b) => b.getAttribute("aria-label")),
    ).toEqual([
      "Name people: show the history",
      "Name someone: show the history",
    ]);
    expect(presence.getByText("sensor.watch_people")).toBeVisible();
    expect(presence.getByText("on")).toBeVisible();
    const boiler = within(panel.getByRole("region", { name: "Boiler" }));
    expect(boiler.getAllByRole("listitem")).toHaveLength(1);
    const loose = within(
      panel.getByRole("list", { name: "Entities without a device" }),
    );
    const rows = loose.getAllByRole("listitem");
    expect(rows.map((r) => r.querySelector("code")?.textContent)).toEqual([
      "sensor.watch_elevation",
      "sensor.watch_lost",
      "lock.front_door",
    ]);
    expect(await loose.findByText("locked")).toBeVisible();
    // The devices come first, then the entities with no device, then the
    // entities that the agent changed (TASK-245).
    const regions = panel.getAllByRole("region").map((r) => r.ariaLabel);
    expect(regions).toEqual([
      "Boiler",
      "Presence",
      "Entities without a device",
      "Entities the agent changed",
    ]);
  });
});
