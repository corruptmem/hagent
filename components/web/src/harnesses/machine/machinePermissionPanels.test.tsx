/**
 * TASK-210.28: the /permissions, /subscriptions and /outputs panels of a
 * machine agent.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MachineSubscription } from "../../api/machinePermissions";
import type { ManagedDevice, OutputState } from "../../api/outputs";
import type {
  Agent,
  AgentDefinition,
  AutomationRights,
  HaTools,
} from "../../api/types";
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

/** The HA access of a definition in the form of TASK-248. */
function ha(change: Partial<HaTools> = {}): HaTools {
  return {
    read: EMPTY,
    control: EMPTY,
    services: { any: true, allow: [] },
    admin: false,
    ...change,
  };
}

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
        ha: ha({ control: { ...EMPTY, entities: ["light.hall"] } }),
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
    [`${BASE}/machine/models`]: {
      model_problem: null,
      allowed_models: [
        {
          key: "openai/one",
          callable: true,
          problem: null,
          problem_code: null,
          effort_cap: "low",
        },
        {
          key: "openai/two",
          callable: false,
          problem: "No price",
          problem_code: "model_not_callable",
          effort_cap: null,
        },
      ],
    },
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
  it("switches an entity to Control with one save of the definition (TASK-248.3)", async () => {
    const { saves } = app(machine());
    const panel = await open("permissions", "Permissions");
    expect(panel.queryByText(/edits of this panel are off/)).toBeNull();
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
    // No level step: only sun.sun joins the control scope.
    expect(save?.definition.tools.ha.control.entities).toEqual([
      "light.hall",
      "sun.sun",
    ]);
    expect(save?.definition.tools.ha.read).toEqual(EMPTY);
    expect(save?.definition.tools.ha.services).toEqual({
      any: true,
      allow: [],
    });
    // The input stays: it feeds the rules stage.
    expect(save?.definition.inputs.entities).toEqual(["sun.sun"]);
    expect(save?.definition.machine.egress).toEqual(["github.com:443"]);
  });

  it("switches a Control row to Read: read all, control the rest", async () => {
    const { saves } = app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: ha({
            read: { ...EMPTY, all: true },
            control: { ...EMPTY, entities: ["light.hall", "lock.front_door"] },
          }),
        },
        inputs: { entities: [], devices: [] },
      }),
    );
    const panel = await open("permissions", "Permissions");
    const lock = within(
      await panel.findByRole("group", { name: "Access to lock.front_door" }),
    );
    await userEvent.click(lock.getByRole("button", { name: "Read" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.ha).toEqual(
      ha({
        read: { ...EMPTY, all: true },
        control: { ...EMPTY, entities: ["light.hall"] },
      }),
    );
  });

  it("says why a Read would change nothing, and saves nothing", async () => {
    const { saves } = app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: ha({
            control: {
              ...EMPTY,
              entities: ["lock.front_door"],
              domains: ["lock"],
            },
          }),
        },
        inputs: { entities: [], devices: [] },
      }),
    );
    const panel = await open("permissions", "Permissions");
    const lock = within(
      await panel.findByRole("group", { name: "Access to lock.front_door" }),
    );
    await userEvent.click(lock.getByRole("button", { name: "Read" }));
    expect(await panel.findByRole("alert")).toHaveTextContent(
      "lock.front_door keeps Control through lock",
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
    expect(saves()[0]?.definition.tools.ha.read.entities).toEqual([
      "lock.front_door",
    ]);
    await userEvent.click(
      await panel.findByRole("button", { name: "Remove sun.sun" }),
    );
    await waitFor(() => {
      expect(saves()).toHaveLength(2);
    });
    expect(saves()[1]?.definition.inputs.entities).toEqual([]);
    expect(saves()[1]?.base_version).toBe(3);
  });

  it("adds all entities with Read as one save (TASK-246)", async () => {
    const { saves } = app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: ha({ services: { any: false, allow: [] } }),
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
    expect(
      panel.queryByRole("combobox", { name: "Entity ID or domain" }),
    ).toBeNull();
    await userEvent.click(panel.getByRole("button", { name: "Add" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.ha).toEqual(
      ha({
        read: { ...EMPTY, all: true },
        services: { any: false, allow: [] },
      }),
    );
    expect(
      await panel.findByRole("button", { name: "Remove All entities" }),
    ).toBeInTheDocument();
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
          ha: ha({ read: { ...EMPTY, entities: ["sun.sun"] } }),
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
    // The first Control row: Any service starts to count (review M1).
    const ask = await screen.findByRole("dialog", {
      name: "Give Control of all entities?",
    });
    expect(ask).toHaveTextContent("Any service is on");
    expect(ask).toHaveTextContent("weather.get_forecasts");
    expect(saves()).toEqual([]);
    await userEvent.click(
      within(ask).getByRole("button", { name: "Keep Any service" }),
    );
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.ha).toEqual(
      ha({
        read: { ...EMPTY, entities: ["sun.sun"] },
        control: { ...EMPTY, all: true },
      }),
    );
  });

  it("asks before a first Control row with Any service on (review M1)", async () => {
    const { saves } = app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: ha({ read: { ...EMPTY, entities: ["lock.front_door"] } }),
        },
        inputs: { entities: [], devices: [] },
      }),
    );
    const panel = await open("permissions", "Permissions");
    expect(
      await panel.findByText(
        "Any service has no effect until a Control row exists.",
      ),
    ).toBeInTheDocument();
    const lock = within(
      await panel.findByRole("group", { name: "Access to lock.front_door" }),
    );
    await userEvent.click(lock.getByRole("button", { name: "Control" }));
    let ask = await screen.findByRole("dialog", {
      name: "Give Control of lock.front_door?",
    });
    expect(ask).toHaveTextContent(
      "the agent can call each direct service (not the indirect ones)",
    );
    await userEvent.click(within(ask).getByRole("button", { name: "Cancel" }));
    expect(saves()).toEqual([]);
    await userEvent.click(lock.getByRole("button", { name: "Control" }));
    ask = await screen.findByRole("dialog", {
      name: "Give Control of lock.front_door?",
    });
    await userEvent.click(
      within(ask).getByRole("button", { name: "Turn Any service off" }),
    );
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    // One save: the Control row and Any service off.
    expect(saves()[0]?.definition.tools.ha).toEqual(
      ha({
        control: { ...EMPTY, entities: ["lock.front_door"] },
        services: { any: false, allow: [] },
      }),
    );
    expect(
      panel.queryByText(
        "Any service has no effect until a Control row exists.",
      ),
    ).toBeNull();
  });

  it("asks before a first Control row of a typed name, with Any service off", async () => {
    const { saves } = app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: ha({
            read: { ...EMPTY, entities: ["sun.sun"] },
            services: { any: false, allow: ["light.turn_on"] },
          }),
        },
        inputs: { entities: [], devices: [] },
      }),
    );
    const panel = await open("permissions", "Permissions");
    await userEvent.click(
      await panel.findByRole("button", { name: /Add an entity or domain/ }),
    );
    await userEvent.type(
      panel.getByRole("combobox", { name: "Entity ID or domain" }),
      "light.hall",
    );
    const access = within(panel.getByRole("group", { name: "Access" }));
    await userEvent.click(access.getByRole("button", { name: "Control" }));
    await userEvent.click(panel.getByRole("button", { name: "Add" }));
    const ask = await screen.findByRole("dialog", {
      name: "Give Control of light.hall?",
    });
    expect(ask).toHaveTextContent(
      "a read data service such as weather.get_forecasts on a Read row needs a listed name",
    );
    expect(ask).not.toHaveTextContent("Any service is on");
    await userEvent.click(
      within(ask).getByRole("button", { name: "Give Control" }),
    );
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.ha).toEqual(
      ha({
        read: { ...EMPTY, entities: ["sun.sun"] },
        control: { ...EMPTY, entities: ["light.hall"] },
        services: { any: false, allow: ["light.turn_on"] },
      }),
    );
  });

  it("asks nothing when the agent has a Control row already", async () => {
    const { saves } = app(machine());
    const panel = await open("permissions", "Permissions");
    const sun = within(
      await panel.findByRole("group", { name: "Access to sun.sun" }),
    );
    await userEvent.click(sun.getByRole("button", { name: "Control" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(screen.queryByRole("dialog", { name: /Give Control/ })).toBeNull();
  });

  it("asks before it removes all entities or the last target (TASK-246)", async () => {
    const { saves } = app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: ha({ control: { ...EMPTY, all: true } }),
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
    expect(ask).toHaveTextContent("The services go too");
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
    expect(saves()[0]?.definition.tools.ha).toEqual(
      ha({ services: { any: false, allow: [] } }),
    );
  });

  it("asks before it removes all entities with Read while others keep Control", async () => {
    const { saves } = app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: ha({
            read: { ...EMPTY, all: true },
            control: { ...EMPTY, entities: ["light.hall"] },
          }),
        },
        inputs: { entities: [], devices: [] },
      }),
    );
    const panel = await open("permissions", "Permissions");
    await userEvent.click(
      await panel.findByRole("button", { name: "Remove All entities" }),
    );
    const ask = await screen.findByRole("dialog", {
      name: "Remove All entities?",
    });
    expect(ask).toHaveTextContent("loses the access to all entities");
    await userEvent.click(within(ask).getByRole("button", { name: "Remove" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.ha).toEqual(
      ha({ control: { ...EMPTY, entities: ["light.hall"] } }),
    );
  });

  it("edits the services: Any service, add from the catalogue, remove", async () => {
    const { saves } = app(machine(), {
      "/api/ha/catalog": {
        stale: false,
        entities: [],
        devices: [],
        areas: [],
        floors: [],
        labels: [],
        domains: ["light"],
        services: ["light.turn_on", "light.turn_off", "script.night"],
      },
    });
    const panel = await open("permissions", "Permissions");
    expect(
      await panel.findByText(/Any service never covers scripts, automations/),
    ).toBeVisible();
    const any = panel.getByRole("checkbox", { name: "Any service" });
    expect(any).toBeChecked();
    // Turning Any off asks first: it cuts access.
    await userEvent.click(any);
    const ask = await screen.findByRole("dialog", {
      name: "Turn off Any service?",
    });
    expect(ask).toHaveTextContent("The agent can then call no service.");
    await userEvent.click(
      within(ask).getByRole("button", { name: "Turn off" }),
    );
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.ha.services).toEqual({
      any: false,
      allow: [],
    });
    expect(
      await panel.findByText(/can call no service yet/),
    ).toBeInTheDocument();
    // Add a service; the catalogue gives suggestions.
    await userEvent.click(panel.getByRole("button", { name: /Add a service/ }));
    const field = panel.getByRole("combobox", { name: "Service" });
    await userEvent.type(field, "light.");
    const options = document.querySelectorAll(
      `#${CSS.escape(field.getAttribute("list") ?? "")} option`,
    );
    expect([...options].map((o) => o.getAttribute("value"))).toEqual([
      "light.turn_on",
      "light.turn_off",
    ]);
    await userEvent.type(field, "turn_on");
    await userEvent.click(panel.getByRole("button", { name: "Add" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(2);
    });
    expect(saves()[1]?.definition.tools.ha.services).toEqual({
      any: false,
      allow: ["light.turn_on"],
    });
    expect(saves()[1]?.definition.tools.ha.control).toEqual({
      ...EMPTY,
      entities: ["light.hall"],
    });
    // The rows show the limit.
    expect(
      await panel.findByText("Control: light.turn_on only"),
    ).toBeInTheDocument();
    await userEvent.click(
      panel.getByRole("button", { name: "Remove light.turn_on" }),
    );
    await waitFor(() => {
      expect(saves()).toHaveLength(3);
    });
    expect(saves()[2]?.definition.tools.ha.services.allow).toEqual([]);
    // Any on again needs no question.
    await userEvent.click(panel.getByRole("checkbox", { name: "Any service" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(4);
    });
    expect(saves()[3]?.definition.tools.ha.services.any).toBe(true);
  });

  it("refuses a wildcard of an indirect service, and marks an indirect name", async () => {
    const { saves } = app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: ha({
            control: { ...EMPTY, entities: ["light.hall"] },
            services: { any: true, allow: ["script.night"] },
          }),
        },
      }),
    );
    const panel = await open("permissions", "Permissions");
    const list = within(
      await panel.findByRole("list", { name: "Allowed services" }),
    );
    expect(
      list.getByText(/Indirect: Any service does not cover it/),
    ).toBeVisible();
    await userEvent.click(panel.getByRole("button", { name: /Add a service/ }));
    await userEvent.type(
      panel.getByRole("combobox", { name: "Service" }),
      "script.*",
    );
    await userEvent.click(panel.getByRole("button", { name: "Add" }));
    expect(await panel.findByRole("alert")).toHaveTextContent(
      "a wildcard never permits a script service",
    );
    expect(saves()).toEqual([]);
  });

  it("offers no services edit without a target", async () => {
    app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: ha({ services: { any: false, allow: [] } }),
        },
        inputs: { entities: [], devices: [] },
      }),
    );
    const panel = await open("permissions", "Permissions");
    expect(
      await panel.findByText(/The services need a Read or Control target/),
    ).toBeVisible();
    expect(panel.getByRole("checkbox", { name: "Any service" })).toBeDisabled();
    expect(panel.queryByRole("button", { name: /Add a service/ })).toBeNull();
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

  it("shows, renews and removes a host that ends by itself (TASK-293.16)", async () => {
    const at = (hours: number) =>
      new Date(Date.now() + hours * 3_600_000).toISOString();
    const [a, b, c] = ["a.example:443", "b.example:443", "c.example:443"];
    const { saves } = app(
      machine({
        machine: {
          notify_critical: false,
          egress: [a, b, c],
          egress_ends: { [a]: at(-1), [b]: at(1) },
        },
      }),
    );
    const panel = await open("permissions", "Permissions");
    const list = within(
      await panel.findByRole("list", { name: "Allowed hosts" }),
    );
    const [first, second, third] = list.getAllByRole("listitem");
    expect(first).toHaveTextContent(/Ended .* cannot reach it/);
    expect(second).toHaveTextContent(/Ends /);
    expect(third).not.toHaveTextContent(/End/);
    expect(panel.queryByLabelText(`Renew ${c}`)).toBeNull();

    await userEvent.selectOptions(panel.getByLabelText(`Renew ${a}`), "1 day");
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    const saved = saves()[0]?.definition.machine;
    expect(saved?.egress).toEqual([a, b, c]);
    expect(saved?.egress_ends?.[b]).toBeDefined();
    const left = Date.parse(saved?.egress_ends?.[a] ?? "") - Date.now();
    expect(Math.abs(left - 86_400_000)).toBeLessThan(60_000);

    await userEvent.selectOptions(panel.getByLabelText(`Renew ${b}`), "Always");
    await waitFor(() => {
      expect(saves()).toHaveLength(2);
    });
    expect(
      Object.keys(saves()[1]?.definition.machine.egress_ends ?? {}),
    ).toEqual([a]);
    await userEvent.click(panel.getByRole("button", { name: `Remove ${a}` }));
    await waitFor(() => {
      expect(saves()).toHaveLength(3);
    });
    expect(saves()[2]?.definition.machine).toEqual({
      notify_critical: false,
      egress: [b, c],
    });

    await userEvent.click(panel.getByRole("button", { name: /Allow a host/ }));
    await userEvent.type(
      panel.getByRole("textbox", { name: "Host and port" }),
      "d.example:443",
    );
    await userEvent.selectOptions(panel.getByLabelText("Time"), "1 hour");
    await userEvent.click(panel.getByRole("button", { name: "Allow" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(4);
    });
    expect(
      Object.keys(saves()[3]?.definition.machine.egress_ends ?? {}),
    ).toEqual(["d.example:443"]);
  });

  describe("the rights on the automations (TASK-290)", () => {
    const RIGHTS = {
      view: false,
      run: { all: false, entities: [] },
      propose: false,
      change: false,
    };
    const having = (automations: Partial<AutomationRights>) =>
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: ha({ automations: { ...RIGHTS, ...automations } }),
        },
      });
    const toggle = (name: string) => ({ name: `Automations: ${name}` });

    it("gives no right by default and saves each one apart", async () => {
      const { saves } = app(machine());
      const panel = await open("permissions", "Permissions");
      const list = await panel.findByRole("list", { name: "Automations" });
      const switches = within(list).getAllByRole("switch");
      expect(switches).toHaveLength(4);
      for (const one of switches) expect(one).not.toBeChecked();
      expect(
        panel.getByText(/runs an automation with full rights/),
      ).toBeVisible();
      expect(panel.getByText(/can hold private data/)).toBeVisible();
      await userEvent.click(panel.getByRole("switch", toggle("View")));
      await waitFor(() => {
        expect(saves()).toHaveLength(1);
      });
      const saved = () => saves().at(-1)?.definition.tools.ha.automations;
      expect(saved()).toEqual({ ...RIGHTS, view: true });
      await waitFor(() => {
        expect(panel.getByRole("switch", toggle("Propose"))).toBeEnabled();
      });
      await userEvent.click(panel.getByRole("switch", toggle("Propose")));
      await waitFor(() => {
        expect(saves()).toHaveLength(2);
      });
      expect(saved()).toEqual({ ...RIGHTS, view: true, propose: true });
    });

    it("asks before it gives the right to change with no question", async () => {
      const { saves } = app(machine());
      const panel = await open("permissions", "Permissions");
      const change = await panel.findByRole(
        "switch",
        toggle("Change with no question"),
      );
      await userEvent.click(change);
      const dialog = () =>
        within(
          screen.getByRole("dialog", {
            name: "Let the agent write automations with no question?",
          }),
        );
      expect(
        dialog().getByText(/control each entity and call each service/),
      ).toBeVisible();
      await userEvent.click(dialog().getByRole("button", { name: "Cancel" }));
      expect(saves()).toEqual([]);
      await userEvent.click(change);
      await userEvent.click(
        dialog().getByRole("button", {
          name: "Give full access through automations",
        }),
      );
      await waitFor(() => {
        expect(saves()).toHaveLength(1);
      });
      expect(saves()[0]?.definition.tools.ha.automations).toEqual({
        ...RIGHTS,
        change: true,
      });
      expect(
        await panel.findByText(/can write automations with no question/),
      ).toBeVisible();
      // Without View it can only add.
      expect(panel.getByText(/can only add automations/)).toBeVisible();
      // To take it away needs no question.
      await userEvent.click(
        panel.getByRole("switch", toggle("Change with no question")),
      );
      await waitFor(() => {
        expect(saves()).toHaveLength(2);
      });
    });

    it("names the automations that the agent can run", async () => {
      const { saves } = app(
        having({ run: { all: false, entities: ["automation.night"] } }),
      );
      const panel = await open("permissions", "Permissions");
      await userEvent.click(
        await panel.findByRole("button", { name: /Let it run an automation/ }),
      );
      await userEvent.type(
        panel.getByRole("combobox", { name: "Automation" }),
        "automation.day",
      );
      await userEvent.click(panel.getByRole("button", { name: "Add" }));
      await waitFor(() => {
        expect(saves()).toHaveLength(1);
      });
      const saved = () => saves().at(-1)?.definition.tools.ha.automations?.run;
      expect(saved()?.entities).toEqual(["automation.night", "automation.day"]);
      await userEvent.click(
        await panel.findByRole("button", { name: "Remove automation.night" }),
      );
      await waitFor(() => {
        expect(saves()).toHaveLength(2);
      });
      expect(saved()?.entities).toEqual(["automation.day"]);
    });

    it("shows an admin with no switch", async () => {
      app(
        machine({
          tools: {
            ...makeAgent().definition.tools,
            ha: ha({ admin: true }),
          },
        }),
      );
      const panel = await open("permissions", "Permissions");
      expect(
        await panel.findByText(/change each automation with no question/),
      ).toBeVisible();
      expect(panel.queryByRole("switch", toggle("View"))).toBeNull();
    });
  });

  it("turns the radio scope on and off (TASK-254.3)", async () => {
    const { saves } = app(machine());
    const panel = await open("permissions", "Permissions");
    const radio = await panel.findByRole("switch", { name: "Radio access" });
    expect(radio).not.toBeChecked();
    expect(panel.getByText("No access")).toBeVisible();
    await userEvent.click(radio);
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.radio).toBe(true);
    await waitFor(() => {
      expect(panel.getByRole("switch", { name: "Radio access" })).toBeChecked();
    });
    await userEvent.click(panel.getByRole("switch", { name: "Radio access" }));
    await waitFor(() => {
      expect(saves()).toHaveLength(2);
    });
    expect(saves()[1]?.definition.tools.radio).toBe(false);
  });

  it("permits a tool of the model provider (TASK-293.5)", async () => {
    const { saves } = app(machine());
    const panel = await open("permissions", "Permissions");
    const list = within(
      await panel.findByRole("list", { name: "Tools of the model provider" }),
    );
    const search = list.getByRole("switch", { name: "Web search" });
    expect(search).not.toBeChecked();
    expect(list.getAllByRole("switch")).toHaveLength(3);
    await userEvent.click(search);
    await waitFor(() => {
      expect(search).toBeChecked();
    });
    expect(saves()[0]?.definition.machine.provider_tools).toEqual([
      "web_search",
    ]);
    await userEvent.click(search);
    await waitFor(() => {
      expect(search).not.toBeChecked();
    });
    expect(saves()[1]?.definition.machine.provider_tools).toEqual([]);
  });

  it("turns the right to change notes on (TASK-291)", async () => {
    const { saves } = app(machine());
    const panel = await open("permissions", "Permissions");
    const notes = await panel.findByRole("switch", { name: "Change notes" });
    expect(notes).not.toBeChecked();
    expect(
      within(panel.getByRole("list", { name: "Notes" })).getByText("Read"),
    ).toBeVisible();
    await userEvent.click(notes);
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.notes).toBe(true);
  });

  it("turns the right to the config files on (TASK-300)", async () => {
    const { saves } = app(machine());
    const panel = await open("permissions", "Permissions");
    const files = await panel.findByRole("switch", {
      name: "Read config files and propose changes",
    });
    expect(files).not.toBeChecked();
    await userEvent.click(files);
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.config_files).toBe(true);
  });

  it("shows the allowed models of the type with no edit, and edits peers", async () => {
    const { saves } = app(machine());
    const panel = await open("permissions", "Permissions");
    const models = within(
      await panel.findByRole("generic", { name: "Allowed models" }),
    );
    expect(models.getByText("openai/*")).toBeVisible();
    const states = await panel.findByRole("list", {
      name: "Model availability",
    });
    expect(states).toHaveTextContent(
      "openai/oneAvailable · Maximum effort low",
    );
    expect(states).toHaveTextContent("openai/twoNo price");
    expect(within(states).queryByRole("button")).toBeNull();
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

  it("confirms loss of independent Read before moving Control exceptions", async () => {
    const agent = machine();
    // Read all replaces the explicit list, but the input keeps its row.
    agent.definition.inputs.entities = ["lock.front_door"];
    agent.definition.tools.ha = ha({
      read: { ...EMPTY, entities: ["lock.front_door"] },
      control: { ...EMPTY, all: true, except: { domains: ["lock"] } },
    });
    const { saves } = app(agent);
    const panel = await open("permissions", "Permissions");
    const row = await panel.findByRole("group", {
      name: "Access to All entities",
    });
    await userEvent.click(within(row).getByRole("button", { name: "Read" }));
    const ask = await screen.findByRole("dialog", {
      name: "Move All entities to Read?",
    });
    expect(ask).toHaveTextContent(/lose Read/);
    expect(ask).toHaveTextContent("lock.front_door");
    expect(saves()).toHaveLength(0);
    await userEvent.click(
      within(ask).getByRole("button", { name: "Move to Read" }),
    );
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.ha.read).toEqual({
      ...EMPTY,
      all: true,
      except: { domains: ["lock"] },
    });
    expect(await panel.findByText("Blocked by an exception")).toBeVisible();
  });

  it("edits scope exceptions and asks before restoring access", async () => {
    const agent = machine();
    agent.definition.tools.ha = ha({
      control: { ...EMPTY, domains: ["lock"] },
    });
    const { saves } = app(agent);
    const panel = await open("permissions", "Permissions");
    const edit = () =>
      panel.findByRole("button", { name: "Exceptions for lock" });
    await userEvent.click(await edit());
    let dialog = within(
      await screen.findByRole("dialog", { name: "Control exceptions" }),
    );
    await userEvent.type(
      dialog.getByRole("combobox", { name: "Entity ID or domain" }),
      "lock.front_door",
    );
    await userEvent.click(
      dialog.getByRole("button", { name: "Add exception" }),
    );
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.tools.ha.control.except?.entities).toEqual([
      "lock.front_door",
    ]);
    await userEvent.click(await edit());
    dialog = within(
      await screen.findByRole("dialog", { name: "Control exceptions" }),
    );
    await userEvent.click(
      dialog.getByRole("button", { name: "Remove exception lock.front_door" }),
    );
    expect(saves()).toHaveLength(1);
    await userEvent.click(
      dialog.getByRole("button", { name: "Restore access" }),
    );
    await waitFor(() => {
      expect(saves()).toHaveLength(2);
    });
    expect(saves()[1]?.definition.tools.ha.control.except).toBeUndefined();
  });

  it("shows the resolved scope after exceptions", async () => {
    const agent = machine();
    agent.definition.tools.ha = ha({
      read: { ...EMPTY, except: { entities: ["sun.sun"] } },
      control: { ...EMPTY, all: true, except: { domains: ["lock"] } },
    });
    app(agent, {
      [`/api/inspect/agents/${AGENT_ID}/permissions`]: {
        version: agent.version,
        registry_stale: false,
        ha: {
          read: { all: false, entities: ["light.hall"] },
          control: { all: false, entities: ["light.hall"] },
        },
      },
    });
    const panel = await open("permissions", "Permissions");
    expect(await panel.findByText(/Read exceptions .*sun.sun/)).toBeVisible();
    expect(panel.getByText(/Control exceptions .*lock/)).toBeVisible();
    expect(
      panel.queryByRole("group", { name: "Access to sun.sun" }),
    ).toBeNull();
    await userEvent
      .setup()
      .click(await panel.findByText("Entities after exceptions"));
    expect(panel.getByText("Control · light.hall")).toBeVisible();
    expect(panel.getByText("Read · light.hall")).toBeVisible();
  });

  it("shows Control of an old output and the services limit, with a switch", async () => {
    // An old output is a control entity since TASK-248.1.
    app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: ha({
            control: {
              ...EMPTY,
              domains: ["lock"],
              entities: ["switch.heater"],
            },
            services: { any: false, allow: ["lock.lock"] },
          }),
        },
        inputs: { entities: [], devices: [] },
      }),
    );
    const panel = await open("permissions", "Permissions");
    const rows = within(
      await panel.findByRole("list", { name: "Home Assistant" }),
    ).getAllByRole("listitem");
    // The entities of the control scope come before its domains.
    const [heater, lock] = rows;
    if (!lock || !heater) throw new Error("two rows expected");
    expect(lock).toHaveTextContent("Control: lock.lock only");
    expect(heater).toHaveTextContent("Control: lock.lock only");
    expect(heater).toHaveTextContent("switch.heater");
    // An old output is an own control entity: it has a switch and a bin.
    const access = within(heater).getByRole("group", {
      name: "Access to switch.heater",
    });
    expect(
      within(access).getByRole("button", { name: "Control" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      within(heater).getByRole("button", { name: "Remove switch.heater" }),
    ).toBeVisible();
  });

  it("keeps the HA edits off until the catalogue answers (I1)", async () => {
    app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: ha({
            control: { ...EMPTY, devices: ["dev1"], entities: ["light.porch"] },
          }),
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
    const access = panel.queryByRole("group", {
      name: "Access to light.porch",
    });
    for (const button of access ? within(access).queryAllByRole("button") : [])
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
        ha: ha({
          control: { ...EMPTY, labels: ["night"], entities: ["light.porch"] },
        }),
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
          ha: ha({ admin: true, services: { any: false, allow: [] } }),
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
    expect(panel.getByText("Admin: each service.")).toBeVisible();
    expect(panel.queryByRole("checkbox", { name: "Any service" })).toBeNull();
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

  it("shows and sets the inbox of a trigger (TASK-266.2)", async () => {
    const { calls } = app(machine(), {
      [`${BASE}/machine/subscriptions`]: {
        items: [sub("door", { inbox: "default" }), sub("old")],
      },
    });
    const panel = await open("subscriptions", "Subscriptions");
    // An older app sends no inbox: its row has no inbox line.
    const change = await panel.findByRole("button", {
      name: /^Change the inbox of/,
    });
    expect(panel.queryByRole("textbox", { name: /^Inbox of/ })).toBeNull();
    await userEvent.click(change);
    const field = panel.getByRole("textbox", { name: /^Inbox of/ });
    expect(field).toHaveValue("default");
    expect(panel.getByRole("button", { name: "Save" })).toBeDisabled();
    await userEvent.clear(field);
    await userEvent.type(field, "sensors");
    await userEvent.click(panel.getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(
        calls.find(
          (c) =>
            c.method === "PUT" &&
            c.path === `${BASE}/machine/subscriptions/door/inbox`,
        )?.body,
      ).toEqual({ inbox: "sensors" });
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
          sub("changing", {
            last_event: denied("registry_changing", "light.test_lamp"),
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
    const [ha, scope, registry, changing, off] = within(
      await panel.findByRole("list", { name: "Subscriptions" }),
    ).getAllByRole("listitem");
    expect(ha).toHaveTextContent(
      "Home Assistant refused the event type test_event",
    );
    expect(ha).toHaveTextContent("Reason: not allowed⟨U+202E⟩ for you");
    expect(changing).toHaveTextContent(
      "The app could not check the scope for this event (light.test_lamp)",
    );
    expect(changing).toHaveTextContent("changes this entity or its device");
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
    app(
      machine({
        tools: {
          ...makeAgent().definition.tools,
          ha: ha({ control: { ...EMPTY, entities: ["lock.front_door"] } }),
        },
      }),
      {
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
      },
    );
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
    // entities that the agent changed (TASK-245). The limits are last
    // (TASK-241.5). Their name comes from their heading, not an aria-label.
    const regions = panel.getAllByRole("region");
    expect(regions.map((r) => r.ariaLabel)).toEqual([
      "Boiler",
      "Presence",
      "Entities without a device",
      "Entities the agent changed",
      "Notes the agent changed",
      null,
    ]);
    expect(regions.at(-1)).toBe(panel.getByRole("region", { name: "Limits" }));
  });
});
