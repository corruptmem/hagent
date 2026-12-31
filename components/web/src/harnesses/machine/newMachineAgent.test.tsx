/**
 * TASK-210.30 and TASK-264.2: the New machine agent page.
 *
 * The page shows the release and the hash of the image before Create, sends
 * the hash that it showed, keeps Create off until an address passes the
 * check, and sends the skills and the limits that the person chose.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type {
  ImageCheck,
  ImageManifest,
  MachineCreate,
} from "../../api/machineNew";
import type { Skill } from "../../api/types";
import {
  NEW_AGENT_TEXT,
  NEW_MACHINE_TEXT as TEXT,
  TEMPLATE_TEXT,
} from "../../help";
import {
  AGENT_ID,
  MACHINE_NEW,
  fakeApi,
  makeAgent,
  makeSkill,
  type Call,
} from "../../test/fakeApi";
import { MANIFEST } from "../../test/fixtures/manifest";
import { renderApp } from "../../test/render";

const OTHER = "https://files.example.com/v2/machine.tar.xz";
const DEFAULT = MACHINE_NEW.image;
const DEFAULT_RELEASE = "default-template-v1.2.1";
const HASH = "3f9c2a18".repeat(8);
const NEW_HASH = "8d41e070".repeat(8);

const INSTALLED: Skill[] = [
  makeSkill({ id: "c".repeat(32), name: "tariff-math" }),
  makeSkill({ id: "d".repeat(32), name: "door-checks" }),
];

/** The values that a test changes while the page is open. */
interface Host {
  broken: boolean;
  hash: string;
  imported: boolean;
  manifest: ImageManifest | null;
  /** The details of a `definition_invalid` answer to the create, or null. */
  refuse: unknown;
}

function setUp(change: Partial<Host> = {}) {
  const host: Host = {
    broken: false,
    hash: HASH,
    imported: false,
    manifest: null,
    refuse: null,
    ...change,
  };
  const created = makeAgent({ version: 1 });
  const api = fakeApi((call: Call) => {
    if (call.method === "GET" && call.path === "/api/skills?owner=shared")
      return { status: 200, body: { skills: INSTALLED } };
    if (call.method === "POST" && call.path === "/api/machine/image/check") {
      const { url } = call.body as { url: string };
      if (host.broken)
        return {
          status: 502,
          body: { error: { code: "fetch_failed", message: "no such host" } },
        };
      const body: ImageCheck = {
        address: url,
        url,
        release: url === DEFAULT ? DEFAULT_RELEASE : null,
        sha256: host.hash,
        imported: host.imported,
        manifest: host.manifest,
        manifest_sha256: host.manifest ? NEW_HASH : null,
      };
      return { status: 200, body };
    }
    if (call.method === "POST" && call.path === "/api/machine/agents") {
      const { image } = call.body as MachineCreate;
      if (image.sha256 !== host.hash)
        return {
          status: 409,
          body: { error: { code: "image_changed", message: "it changed" } },
        };
      if (host.refuse)
        return {
          status: 422,
          body: {
            error: {
              code: "definition_invalid",
              message: "the agent definition is not valid",
              details: host.refuse,
            },
          },
        };
      return { status: 201, body: created };
    }
    return undefined;
  });
  return { api, host };
}

async function form(container: HTMLElement): Promise<HTMLElement> {
  return waitFor(() => {
    const el = container.querySelector<HTMLElement>("form.new-agent");
    if (!el?.querySelector('[data-path="operator_instructions"]'))
      throw new Error("no form");
    return el;
  });
}

function posted(calls: Call[]): MachineCreate {
  const call = calls.find(
    (c) => c.method === "POST" && c.path === "/api/machine/agents",
  );
  if (!call) throw new Error("no create");
  return call.body as MachineCreate;
}

describe("the New machine agent page (TASK-210.30)", () => {
  it("shows the board texts and the real defaults", async () => {
    setUp();
    const { container } = renderApp("/agents/new/machine");
    const el = await form(container);
    expect(screen.getByText(NEW_AGENT_TEXT.machineIntro)).toBeInTheDocument();
    expect(within(el).getByLabelText(NEW_AGENT_TEXT.brief)).toHaveAttribute(
      "placeholder",
      TEXT.briefPlaceholder,
    );
    expect(
      screen.getByRole("complementary", { name: NEW_AGENT_TEXT.guideTitle }),
    ).toBeInTheDocument();
    expect(
      within(el).getByText(TEXT.defaultLimits(MACHINE_NEW.limits)),
    ).toBeInTheDocument();
    const chips = within(el).getByRole("list", { name: TEXT.defaultSkills });
    expect(within(chips).getByText("tariff-math")).toBeInTheDocument();
    expect(
      within(el).getByRole("button", { name: TEXT.create }),
    ).toBeInTheDocument();
  });

  it("creates a machine from the default image with the default skills and budget", async () => {
    const { api } = setUp();
    const { router, container } = renderApp("/agents/new/machine");
    const el = await form(container);
    await userEvent.type(within(el).getByLabelText("Name"), "Planner");
    // The page shows the address, the release and the hash before Create.
    expect(within(el).getByLabelText(TEXT.image)).toHaveValue(DEFAULT);
    expect(await within(el).findByText(HASH)).toBeInTheDocument();
    expect(
      within(el).getByText(TEXT.release(DEFAULT_RELEASE), { exact: false }),
    ).toBeInTheDocument();
    await userEvent.click(
      within(el).getByRole("button", { name: TEXT.create }),
    );
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
    });
    const body = posted(api.calls);
    expect(body.image).toEqual({
      url: DEFAULT,
      sha256: HASH,
      manifest_sha256: null,
    });
    // An image with no manifest: no group and no field (TASK-297.1).
    expect(within(el).queryByLabelText(TEXT.templateSkills)).toBeNull();
    expect(within(el).queryByLabelText(TEXT.templateSettings)).toBeNull();
    expect(body.definition.machine).not.toHaveProperty("template");
    expect(body.definition.kind).toBe("machine");
    expect(body.definition.skills).toEqual([
      { name: "tariff-math", version: null },
    ]);
    expect(body.definition.budget.daily_usd).toBe(0.5);
    // No own limits: the machine defaults hold no value (the fixture is
    // the default definition of a machine agent since TASK-255.3).
    expect(
      Object.values(body.definition.machine.limits ?? {}).every(
        (v) => v === null,
      ),
    ).toBe(true);
  });

  it("shows why an address fails and checks it again", async () => {
    const { host } = setUp({ broken: true });
    const { container } = renderApp("/agents/new/machine");
    const el = await form(container);
    await userEvent.type(within(el).getByLabelText("Name"), "Planner");
    await within(el).findByText(/no such host/);
    const create = within(el).getByRole("button", { name: TEXT.create });
    expect(create).toBeDisabled();
    host.broken = false;
    await userEvent.click(within(el).getByRole("button", { name: TEXT.check }));
    await within(el).findByText(HASH);
    expect(create).toBeEnabled();
  });

  it("creates a machine from another image", async () => {
    const { api } = setUp();
    const { container } = renderApp("/agents/new/machine");
    const el = await form(container);
    await userEvent.type(within(el).getByLabelText("Name"), "Planner");
    await within(el).findByText(HASH);
    const create = within(el).getByRole("button", { name: TEXT.create });
    expect(create).toBeEnabled();
    const field = within(el).getByLabelText(TEXT.image);
    await userEvent.clear(field);
    await userEvent.type(field, OTHER);
    // The shown hash is not the hash of the new address.
    expect(create).toBeDisabled();
    expect(within(el).queryByText(HASH)).toBeNull();
    await userEvent.type(field, "{Enter}");
    await within(el).findByText(HASH);
    expect(within(el).getByText(new RegExp(TEXT.noRelease))).toBeVisible();
    await userEvent.click(create);
    await waitFor(() => {
      expect(posted(api.calls).image).toMatchObject({
        url: OTHER,
        sha256: HASH,
      });
    });
  });

  it("goes back to the default image", async () => {
    setUp();
    const { container } = renderApp("/agents/new/machine");
    const el = await form(container);
    const field = within(el).getByLabelText(TEXT.image);
    await userEvent.clear(field);
    await userEvent.type(field, `${OTHER}{Enter}`);
    await userEvent.click(
      within(el).getByRole("button", { name: TEXT.useDefault }),
    );
    expect(field).toHaveValue(DEFAULT);
    await within(el).findByText(TEXT.release(DEFAULT_RELEASE), {
      exact: false,
    });
  });

  it("shows the new hash when the image changed after the check", async () => {
    const { host } = setUp();
    const { container } = renderApp("/agents/new/machine");
    const el = await form(container);
    await userEvent.type(within(el).getByLabelText("Name"), "Planner");
    await within(el).findByText(HASH);
    host.hash = NEW_HASH;
    await userEvent.click(
      within(el).getByRole("button", { name: TEXT.create }),
    );
    await within(el).findByText(/it changed/);
    await within(el).findByText(NEW_HASH);
  });

  it("removes the package hosts before the first start", async () => {
    const { api } = setUp();
    const { container } = renderApp("/agents/new/machine");
    const el = await form(container);
    await userEvent.type(within(el).getByLabelText("Name"), "Planner");
    await within(el).findByText(HASH);
    await userEvent.click(within(el).getByLabelText(TEXT.pypi));
    await userEvent.click(
      within(el).getByRole("button", { name: TEXT.create }),
    );
    await waitFor(() => {
      expect(posted(api.calls).definition.machine.egress).toEqual([]);
    });
  });

  it("names both budgets and where to raise the harness budget", async () => {
    setUp({
      refuse: [
        {
          loc: ["budget", "daily_usd"],
          msg: "the daily budget is at most 2.00 USD, the daily budget of all machine agents together (settings)",
          type: "limit_above_setting",
          ctx: { value: 5, limit: 2, kind: "machine" },
        },
        {
          loc: ["machine", "limits", "cpus"],
          msg: "the CPU time is at most 1 CPUs (machine settings)",
          type: "limit_above_setting",
          ctx: { value: 2, limit: 1, kind: "machine" },
        },
      ],
    });
    const { container } = renderApp("/agents/new/machine");
    const el = await form(container);
    await userEvent.type(within(el).getByLabelText("Name"), "Planner");
    await within(el).findByText(HASH);
    await userEvent.click(within(el).getByLabelText(TEXT.limits));
    const budget = within(el).getByLabelText(TEXT.budget);
    await userEvent.clear(budget);
    await userEvent.type(budget, "5");
    await userEvent.click(
      within(el).getByRole("button", { name: TEXT.create }),
    );
    const alert = await within(el).findByRole("alert");
    expect(alert).toHaveTextContent(`${TEXT.budget}:`);
    expect(alert).toHaveTextContent(`${TEXT.cpus}:`);
    expect(alert).toHaveTextContent("$5.00");
    expect(alert).toHaveTextContent("$2.00");
    expect(alert).toHaveTextContent(/Raise the harness budget/);
    expect(alert.textContent).not.toContain("Daily budget (USD)");
    expect(alert.textContent).not.toContain("CPU time (CPUs)");
    expect(alert.textContent).not.toContain("budget.daily_usd");
    expect(
      within(alert).getByRole("link", {
        name: "Settings › Machine agents › Budget",
      }),
    ).toHaveAttribute("href", "/settings/machine/budget");
  });

  it("sends the chosen skills and limits", async () => {
    const { api } = setUp();
    const { container } = renderApp("/agents/new/machine");
    const el = await form(container);
    await userEvent.type(within(el).getByLabelText("Name"), "Planner");
    await userEvent.click(within(el).getByLabelText(TEXT.skills));
    const list = await within(el).findByRole("list", { name: TEXT.installed });
    await userEvent.click(
      within(list).getByRole("switch", { name: /tariff-math/ }),
    );
    await userEvent.click(
      within(list).getByRole("switch", { name: /door-checks/ }),
    );
    await userEvent.click(within(el).getByLabelText(TEXT.limits));
    const memory = within(el).getByLabelText(TEXT.memory);
    expect(memory).toHaveAttribute("max", "2048");
    await userEvent.clear(memory);
    await userEvent.type(memory, "512");
    const cpus = within(el).getByLabelText(TEXT.cpus);
    await userEvent.clear(cpus);
    await userEvent.type(cpus, "0.5");
    const budget = within(el).getByLabelText(TEXT.budget);
    await userEvent.clear(budget);
    await userEvent.type(budget, "0.25");
    await within(el).findByText(HASH);
    await userEvent.click(
      within(el).getByRole("button", { name: TEXT.create }),
    );
    await waitFor(() => {
      expect(api.calls.some((c) => c.path === "/api/machine/agents")).toBe(
        true,
      );
    });
    const body = posted(api.calls);
    expect(body.definition.skills).toEqual([
      { name: "door-checks", version: null },
    ]);
    expect(body.definition.machine.limits).toEqual({
      memory_mib: 512,
      cpus: 0.5,
      disk_gib: 8,
    });
    expect(body.definition.budget.daily_usd).toBe(0.25);
  });
});

describe("the skills and the settings of the template (TASK-297.1)", () => {
  async function open(change: Partial<Host> = {}) {
    const { api, host } = setUp({ manifest: MANIFEST, ...change });
    const { container } = renderApp("/agents/new/machine");
    const el = await form(container);
    await userEvent.type(within(el).getByLabelText("Name"), "Planner");
    await within(el).findByText(HASH);
    const create = async () => {
      await userEvent.click(
        within(el).getByRole("button", { name: TEXT.create }),
      );
      await waitFor(() => posted(api.calls));
      return posted(api.calls);
    };
    return { el: within(el), host, create };
  }

  it("needs only a name, and folds the choices away", async () => {
    const { el, create } = await open();
    const chips = el.getByRole("list", { name: TEXT.templateSkillsOn });
    expect(chips).toHaveTextContent("Services");
    expect(chips).not.toHaveTextContent("Charts");
    expect(el.getByText(/Length of the history, Search/)).toBeVisible();
    expect(el.queryByRole("list", { name: TEMPLATE_TEXT.settings })).toBeNull();
    const body = await create();
    expect(body.image.manifest_sha256).toBe(NEW_HASH);
    expect(body.definition.machine.template).toEqual({
      skills: {},
      settings: {},
    });
  });

  it("sends only what differs from the defaults", async () => {
    const { el, create } = await open();
    await userEvent.click(el.getByLabelText(TEXT.templateSkills));
    await userEvent.click(el.getByRole("switch", { name: "Charts on" }));
    // Off and on again is no choice.
    await userEvent.click(el.getByRole("switch", { name: "Services on" }));
    await userEvent.click(el.getByRole("switch", { name: "Services on" }));
    await userEvent.click(el.getByLabelText(TEXT.templateSettings));
    const history = el.getByLabelText("Length of the history");
    expect(history).toHaveValue("60000");
    await userEvent.selectOptions(history, "20000");
    expect(history).toHaveAccessibleDescription(/Costs less/);
    await userEvent.click(el.getByRole("switch", { name: "Search" }));
    const steps = el.getByLabelText("Steps");
    await userEvent.type(steps, "500");
    expect(steps).toHaveAccessibleDescription(/Give at most 100/);
    await userEvent.clear(steps);
    await userEvent.type(steps, "35");
    await userEvent.type(el.getByLabelText("Tone"), "calm");
    await userEvent.selectOptions(el.getByLabelText("Effort"), "high");
    const body = await create();
    expect(body.definition.machine.template).toEqual({
      skills: { charts: true },
      settings: {
        AGENTD_HISTORY_TOKENS: "20000",
        SEARCH: false,
        STEPS: 35,
        EFFORT: "high",
      },
    });
  });

  it("forgets the choices when a person folds a group or takes another image", async () => {
    const { el, host, create } = await open();
    await userEvent.click(el.getByLabelText(TEXT.templateSkills));
    await userEvent.click(el.getByRole("switch", { name: "Charts on" }));
    await userEvent.click(el.getByLabelText(TEXT.templateSkills));
    await userEvent.click(el.getByLabelText(TEXT.templateSettings));
    await userEvent.click(el.getByRole("switch", { name: "Search" }));
    host.manifest = null;
    const field = el.getByLabelText(TEXT.image);
    await userEvent.clear(field);
    await userEvent.type(field, `${OTHER}{Enter}`);
    await el.findByText(HASH);
    expect(el.queryByLabelText(TEXT.templateSettings)).toBeNull();
    const body = await create();
    expect(body.definition.machine).not.toHaveProperty("template");
  });

  it("shows the defaults again for another image with the same manifest", async () => {
    const { el, host, create } = await open();
    await userEvent.click(el.getByLabelText(TEXT.templateSkills));
    await userEvent.click(el.getByRole("switch", { name: "Charts on" }));
    await userEvent.click(el.getByLabelText(TEXT.templateSettings));
    await userEvent.click(el.getByRole("switch", { name: "Search" }));
    host.hash = NEW_HASH;
    const field = el.getByLabelText(TEXT.image);
    await userEvent.clear(field);
    await userEvent.type(field, `${OTHER}{Enter}`);
    await el.findByText(NEW_HASH);
    // What the page shows and what it sends are the same.
    const chips = el.getByRole("list", { name: TEXT.templateSkillsOn });
    expect(chips).not.toHaveTextContent("Charts");
    expect(el.getByLabelText(TEXT.templateSkills)).not.toBeChecked();
    expect(el.getByLabelText(TEXT.templateSettings)).not.toBeChecked();
    const body = await create();
    expect(body.image.sha256).toBe(NEW_HASH);
    expect(body.definition.machine.template).toEqual({
      skills: {},
      settings: {},
    });
  });

  it("keeps the choices on the page after a new check of the same image", async () => {
    const { el, create } = await open();
    await userEvent.click(el.getByLabelText(TEXT.templateSkills));
    await userEvent.click(el.getByRole("switch", { name: "Charts on" }));
    await userEvent.click(el.getByLabelText(TEXT.templateSettings));
    await userEvent.type(el.getByLabelText("Steps"), "35");
    const field = el.getByLabelText(TEXT.image);
    await userEvent.type(field, "x");
    expect(el.queryByLabelText(TEXT.templateSkills)).toBeNull();
    await userEvent.type(field, "{Backspace}{Enter}");
    expect(await el.findByRole("switch", { name: "Charts on" })).toBeChecked();
    expect(el.getByLabelText("Steps")).toHaveValue(35);
    const body = await create();
    expect(body.definition.machine.template).toEqual({
      skills: { charts: true },
      settings: { STEPS: 35 },
    });
  });

  it("sends an empty value of a choice, and asks for whole numbers", async () => {
    const { el, create } = await open();
    await userEvent.click(el.getByLabelText(TEXT.templateSettings));
    await userEvent.selectOptions(el.getByLabelText("Prefix"), "No prefix");
    expect(el.getByLabelText("Prefix")).toHaveValue("");
    await userEvent.type(el.getByLabelText("Steps"), "1.5");
    expect(el.getByLabelText("Steps")).toBeValid();
    const tokens = el.getByLabelText("Tokens");
    await userEvent.type(tokens, "1200.5");
    expect(tokens).toHaveAccessibleDescription(/Give a whole number/);
    await userEvent.clear(tokens);
    await userEvent.type(tokens, "1200");
    expect(tokens).toBeValid();
    const body = await create();
    expect(body.definition.machine.template?.settings).toEqual({
      PREFIX: "",
      STEPS: 1.5,
      TOKENS: 1200,
    });
  });

  it("names the setting that the app refuses", async () => {
    const { el } = await open({
      refuse: [
        {
          loc: ["machine", "template", "settings", "STEPS"],
          msg: "the number must be at most 100",
          type: "template_choice",
        },
      ],
    });
    await userEvent.click(el.getByRole("button", { name: TEXT.create }));
    const alert = await el.findByRole("alert");
    expect(alert).toHaveTextContent(/Steps: the number must be at most 100/);
  });

  it("shows the texts of the image as plain text", async () => {
    const [first, ...others] = MANIFEST.skills;
    if (!first) throw new Error("no skill");
    const bad = { ...first, title: "<img src=x>\u202eevil" };
    const { el } = await open({
      manifest: { ...MANIFEST, skills: [bad, ...others] },
    });
    await userEvent.click(el.getByLabelText(TEXT.templateSkills));
    const list = el.getByRole("list", { name: TEMPLATE_TEXT.skills });
    expect(list).toHaveTextContent("<img src=x>");
    expect(list.querySelector("img")).toBeNull();
    expect(list.textContent).not.toContain("\u202e");
  });
});
