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
import type { ImageCheck, MachineCreate } from "../../api/machineNew";
import type { Skill } from "../../api/types";
import { NEW_AGENT_TEXT, NEW_MACHINE_TEXT as TEXT } from "../../help";
import {
  AGENT_ID,
  MACHINE_NEW,
  fakeApi,
  makeAgent,
  makeSkill,
  type Call,
} from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const OTHER = "https://files.example.com/v2/machine.tar.xz";
const DEFAULT = MACHINE_NEW.image;
const DEFAULT_RELEASE = "default-template-v1.2.0";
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
  /** The details of a `definition_invalid` answer to the create, or null. */
  refuse: unknown;
}

function setUp(change: Partial<Host> = {}) {
  const host: Host = {
    broken: false,
    hash: HASH,
    imported: false,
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
    expect(body.image).toEqual({ url: DEFAULT, sha256: HASH });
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
      expect(posted(api.calls).image).toEqual({ url: OTHER, sha256: HASH });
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
