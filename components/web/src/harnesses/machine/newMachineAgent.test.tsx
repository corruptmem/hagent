/**
 * TASK-210.30: the New machine agent page.
 *
 * The page shows what a template holds before Create, sends the commit
 * that the check showed, keeps Create off until a template passes the
 * check, and sends the skills and the limits that the person chose.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { MachineCreate, TemplatePreview } from "../../api/machineNew";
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

const URL_TEXT = "https://git.example.com/owner/planner.git";
const MAIN = `3f9c2a1${"0".repeat(33)}`;
const DEV = `8d41e07${"0".repeat(33)}`;

const FINGERPRINT = "SHA256:nThbg6kXUpJWGl7E1IGOCspRomTxdCARLviKw6E5SY8";
const INSTALLED: Skill[] = [
  makeSkill({ id: "c".repeat(32), name: "tariff-math" }),
  makeSkill({ id: "d".repeat(32), name: "door-checks" }),
];

function preview(ref: string): TemplatePreview {
  return {
    url: URL_TEXT,
    ref,
    ref_kind: "branch",
    commit: ref === "dev" ? DEV : MAIN,
    default_ref: "main",
    refs: [
      { name: "main", kind: "branch", commit: MAIN },
      { name: "dev", kind: "branch", commit: DEV },
    ],
    manifest: true,
    base: { name: "debian-13", label: "Debian 13" },
    setup: "setup.sh",
    agent: "agent/main.py",
    ports: [{ name: "chat", mode: "ui", port: 8080 }],
    files: 4,
    bytes: 100,
    skipped: [],
    host_key:
      ref === "dev"
        ? {
            host: "git.example.org",
            type: "ssh-ed25519",
            fingerprint: FINGERPRINT,
            first_use: true,
          }
        : null,
  };
}

const DEFAULT_URL = MACHINE_NEW.template ?? "";

function setUp(broken: { template: boolean } = { template: false }) {
  const created = makeAgent({ version: 1 });
  return fakeApi((call: Call) => {
    if (call.method === "GET" && call.path === "/api/skills?owner=shared")
      return { status: 200, body: { skills: INSTALLED } };
    if (call.method === "POST" && call.path === "/api/machine/template/check") {
      const body = call.body as { url: string; ref?: string | null };
      if (broken.template)
        return {
          status: 502,
          body: { error: { code: "git_failed", message: "no such host" } },
        };
      return {
        status: 200,
        body: { ...preview(body.ref ?? "main"), url: body.url },
      };
    }
    if (call.method === "POST" && call.path === "/api/machine/agents")
      return { status: 201, body: created };
    return undefined;
  });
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
    const group = within(el).getByRole("radiogroup", { name: TEXT.base });
    expect(
      within(group).getByRole("radio", { name: new RegExp(TEXT.defaultTitle) }),
    ).toHaveAttribute("aria-checked", "true");
    expect(
      within(el).getByText(TEXT.defaultLimits(MACHINE_NEW.limits)),
    ).toBeInTheDocument();
    const chips = within(el).getByRole("list", { name: TEXT.defaultSkills });
    expect(within(chips).getByText("tariff-math")).toBeInTheDocument();
    expect(
      within(el).getByRole("button", { name: TEXT.create }),
    ).toBeInTheDocument();
  });

  it("creates a machine from the default template with the default skills and budget", async () => {
    const api = setUp();
    const { router, container } = renderApp("/agents/new/machine");
    const el = await form(container);
    await userEvent.type(within(el).getByLabelText("Name"), "Planner");
    // The page shows the repository and the commit before Create.
    expect(within(el).getByText(DEFAULT_URL)).toBeInTheDocument();
    await within(el).findByText(/Template found at/);
    await userEvent.click(
      within(el).getByRole("button", { name: TEXT.create }),
    );
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
    });
    const body = posted(api.calls);
    expect(body.template).toEqual({
      url: DEFAULT_URL,
      ref: "main",
      ref_kind: "branch",
      commit: MAIN,
    });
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

  it("lets a person take another repository when the default one fails", async () => {
    const broken = { template: true };
    const api = setUp(broken);
    const { container } = renderApp("/agents/new/machine");
    const el = await form(container);
    await userEvent.type(within(el).getByLabelText("Name"), "Planner");
    await within(el).findByText(/no such host/);
    const create = within(el).getByRole("button", { name: TEXT.create });
    expect(create).toBeDisabled();
    broken.template = false;
    await userEvent.click(
      within(el).getByRole("button", { name: TEXT.tryAgain }),
    );
    await within(el).findByText(/Template found at/);
    expect(create).toBeEnabled();
    await userEvent.click(
      within(el).getByRole("radio", { name: new RegExp(TEXT.templateTitle) }),
    );
    await userEvent.type(
      within(el).getByLabelText(TEXT.repository),
      `${URL_TEXT}{Enter}`,
    );
    await within(el).findByText(/Template found at/);
    await userEvent.click(create);
    await waitFor(() => {
      expect(posted(api.calls).template?.url).toBe(URL_TEXT);
    });
  });

  it("removes the package hosts before the first start", async () => {
    const api = setUp();
    const { container } = renderApp("/agents/new/machine");
    const el = await form(container);
    await userEvent.type(within(el).getByLabelText("Name"), "Planner");
    await within(el).findByText(/Template found at/);
    await userEvent.click(within(el).getByLabelText(TEXT.pypi));
    await userEvent.click(
      within(el).getByRole("button", { name: TEXT.create }),
    );
    await waitFor(() => {
      expect(posted(api.calls).definition.machine.egress).toEqual([]);
    });
  });

  it("shows the template before Create and sends the shown commit", async () => {
    const api = setUp();
    const { router, container } = renderApp("/agents/new/machine");
    const el = await form(container);
    await userEvent.type(within(el).getByLabelText("Name"), "Planner");
    await userEvent.click(
      within(el).getByRole("radio", { name: new RegExp(TEXT.templateTitle) }),
    );
    const create = within(el).getByRole("button", { name: TEXT.create });
    // No check yet: Create is off.
    expect(create).toBeDisabled();
    const field = within(el).getByLabelText(TEXT.repository);
    await userEvent.type(field, `${URL_TEXT}{Enter}`);
    const line = await within(el).findByText(/Template found at/);
    expect(within(el).queryByText(/First connection/)).toBeNull();
    expect(line.textContent).toBe(
      "Template found at 3f9c2a1 · Debian 13 · setup script · agent/main.py · 1 chat port",
    );
    // A pick of another branch checks again.
    await userEvent.click(
      within(el).getByRole("button", { name: `${TEXT.ref}: main` }),
    );
    const menu = within(el).getByRole("listbox", { name: TEXT.ref });
    await userEvent.click(within(menu).getByRole("option", { name: /dev/ }));
    await within(el).findByText(/8d41e07/);
    // The first connection to an SSH host shows the host key (review I4).
    expect(within(el).getByText(FINGERPRINT)).toBeInTheDocument();
    expect(
      within(el).getByText(/First connection to git\.example\.org/),
    ).toBeInTheDocument();
    expect(create).toBeEnabled();
    await userEvent.click(create);
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
    });
    expect(posted(api.calls).template).toEqual({
      url: URL_TEXT,
      ref: "dev",
      ref_kind: "branch",
      commit: DEV,
    });
  });

  it("turns Create off again when the URL changes after the check", async () => {
    setUp();
    const { container } = renderApp("/agents/new/machine");
    const el = await form(container);
    await userEvent.type(within(el).getByLabelText("Name"), "Planner");
    await userEvent.click(
      within(el).getByRole("radio", { name: new RegExp(TEXT.templateTitle) }),
    );
    const field = within(el).getByLabelText(TEXT.repository);
    await userEvent.type(field, `${URL_TEXT}{Enter}`);
    await within(el).findByText(/Template found at/);
    const create = within(el).getByRole("button", { name: TEXT.create });
    expect(create).toBeEnabled();
    await userEvent.type(field, "x");
    expect(create).toBeDisabled();
    expect(within(el).queryByText(/Template found at/)).toBeNull();
  });

  it("sends the chosen skills and limits", async () => {
    const api = setUp();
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
    await within(el).findByText(/Template found at/);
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

  it("never sends a deploy key without a template", async () => {
    const api = setUp();
    const { container } = renderApp("/agents/new/machine");
    const el = await form(container);
    await userEvent.type(within(el).getByLabelText("Name"), "Planner");
    await userEvent.click(
      within(el).getByRole("radio", { name: new RegExp(TEXT.templateTitle) }),
    );
    await userEvent.click(within(el).getByText(TEXT.privateRepo));
    await userEvent.type(within(el).getByLabelText(TEXT.deployKey), "key");
    await userEvent.click(
      within(el).getByRole("radio", { name: new RegExp(TEXT.defaultTitle) }),
    );
    await within(el).findByText(/Template found at/);
    await userEvent.click(
      within(el).getByRole("button", { name: TEXT.create }),
    );
    await waitFor(() => {
      expect(api.calls.some((c) => c.path === "/api/machine/agents")).toBe(
        true,
      );
    });
    expect(posted(api.calls).deploy_key).toBeNull();
    expect(posted(api.calls).template?.url).toBe(DEFAULT_URL);
  });
});
