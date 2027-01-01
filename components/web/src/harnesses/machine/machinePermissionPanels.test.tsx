/**
 * TASK-210.28: the /permissions, /subscriptions and /outputs panels of a
 * machine agent.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MachineSubscription } from "../../api/machinePermissions";
import type { Agent, AgentDefinition, HaTools } from "../../api/types";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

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

  it("turns the standard list on with one switch and no copy of its hosts (TASK-321)", async () => {
    const { saves } = app(machine());
    const panel = await open("permissions", "Permissions");
    await userEvent.click(
      await panel.findByRole("switch", {
        name: "Allow common developer sites",
      }),
    );
    await waitFor(() => {
      expect(saves()).toHaveLength(1);
    });
    expect(saves()[0]?.definition.machine).toEqual({
      notify_critical: false,
      egress: ["github.com:443"],
      egress_standard: true,
    });
  });

  describe("the rights on the automations (TASK-290)", () => {
    const RIGHTS = {
      view: false,
      run: { all: false, entities: [] },
      propose: false,
      change: false,
    };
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

  it("asks before it gives full access through automations", async () => {
    const { saves } = app(machine());
    const panel = await open("permissions", "Permissions");
    await userEvent.click(
      await panel.findByRole("switch", {
        name: "Automations: Change with no question",
      }),
    );
    const ask = within(
      await screen.findByRole("dialog", { name: /with no question\?$/ }),
    );
    await userEvent.click(ask.getByRole("button", { name: "Cancel" }));
    expect(saves()).toEqual([]);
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
});
