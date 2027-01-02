/**
 * TASK-297.1: the choices for the template of a machine, later on the page of the
 * agent: the Skills panel and the Settings panel. TASK-327: the limits of the machine.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { AgentImage, ImageManifest } from "../../api/machineNew";
import type { Agent, MachineLimits, MachineTemplate } from "../../api/types";
import { AGENT_SKILLS, TEMPLATE_TEXT as TEXT } from "../../help";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { MANIFEST } from "../../test/fixtures/manifest";
import { renderApp } from "../../test/render";
import { clearDrafts } from "./fieldDraft";

const BASE = `/api/agents/${AGENT_ID}`;
Element.prototype.scrollIntoView = () => undefined;
beforeEach(clearDrafts);

const imageOf = (manifest: ImageManifest | null): AgentImage => ({
  address: "https://files.example.com/v1/machine.tar.xz",
  url: "https://files.example.com/v1/machine.tar.xz",
  release: "v1.0.0",
  sha256: "3f9c2a18".repeat(8),
  created_at: "2026-12-25T10:00:00+00:00",
  manifest,
});

function app({
  image = imageOf(MANIFEST),
  template,
  limits,
}: {
  image?: AgentImage | null;
  template?: MachineTemplate;
  limits?: MachineLimits;
} = {}) {
  const made = makeAgent();
  const now: { agent: Agent; refuse: string | null } = {
    agent: {
      ...made,
      definition: {
        ...made.definition,
        kind: "machine",
        machine: {
          ...made.definition.machine,
          ...(template && { template }),
          ...(limits && { limits }),
        },
      },
    },
    refuse: null,
  };
  const { calls } = fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    if (call.method === "PUT" && path === BASE) {
      if (now.refuse)
        return {
          status: 422,
          body: { error: { code: "refused", message: now.refuse } },
        };
      const { definition } = call.body as Pick<Agent, "definition">;
      now.agent = { ...now.agent, definition, version: now.agent.version + 1 };
      return { status: 200, body: now.agent };
    }
    if (call.method !== "GET") return undefined;
    if (path === BASE) return { status: 200, body: now.agent };
    if (path === "/api/skills") return { status: 200, body: { skills: [] } };
    // A person set the memory in Incus.
    if (path === `${BASE}/machine/limits`)
      return {
        status: 200,
        body: {
          limits: [
            { field: "memory_mib", limit: 1228, used: 812 },
            { field: "disk_gib", limit: 8, used: 2 },
            { field: "cpus", limit: 1, used: null },
          ],
        },
      };
    if (path === `${BASE}/machine/image`)
      return { status: 200, body: { image } };
    return undefined;
  });
  const saved = () =>
    calls
      .filter((c) => c.method === "PUT" && c.path === BASE)
      .map((c) => (c.body as Agent).definition.machine.template);
  const limitsNow = () => now.agent.definition.machine.limits;
  return { now, saved, limitsNow };
}

async function open(view: string, title: string) {
  renderApp(`/agents/${AGENT_ID}/chat?view=${view}`);
  return within(await screen.findByRole("dialog", { name: title }));
}

describe("the skills of the template", () => {
  it("stand in a group of their own, and a switch saves at once", async () => {
    const { saved } = app();
    const panel = await open("skills", "Skills");
    const list = within(await panel.findByRole("list", { name: TEXT.skills }));
    expect(
      panel.getByRole("heading", { name: AGENT_SKILLS.title }),
    ).toBeVisible();
    expect(list.getByRole("switch", { name: "Services on" })).toBeChecked();
    const charts = list.getByRole("switch", { name: "Charts on" });
    expect(charts).not.toBeChecked();
    await userEvent.click(charts);
    await waitFor(() => {
      expect(charts).toBeChecked();
    });
    expect(saved()).toEqual([{ skills: { charts: true }, settings: {} }]);
    // Back to the default: the definition holds no choice.
    await waitFor(() => {
      expect(charts).toBeEnabled();
    });
    await userEvent.click(charts);
    await waitFor(() => {
      expect(saved().at(-1)).toEqual({ skills: {}, settings: {} });
    });
  });

  it("show why a save failed, and the switch goes back", async () => {
    const { now } = app();
    const panel = await open("skills", "Skills");
    const charts = await panel.findByRole("switch", { name: "Charts on" });
    now.refuse = "the app is in maintenance";
    await userEvent.click(charts);
    await panel.findByText(/the app is in maintenance/);
    expect(charts).not.toBeChecked();
  });
});

function holdSave() {
  let release = () => {};
  const promise = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { promise, release };
}

describe("the settings of the template", () => {
  it("shows a pick while it saves and restores the saved value on error", async () => {
    const { now, saved } = app();
    const fetch = globalThis.fetch;
    let pending = holdSave();
    vi.stubGlobal(
      "fetch",
      async (input: RequestInfo | URL, init?: RequestInit) => {
        if (init?.method === "PUT") await pending.promise;
        return fetch(input, init);
      },
    );
    const panel = await open("settings", "Settings");
    const effort = await panel.findByLabelText("Effort");
    await userEvent.selectOptions(effort, "medium");
    expect(effort).toHaveValue("medium");
    expect(effort).toBeDisabled();
    expect(saved()).toEqual([]);
    pending.release();
    expect(await panel.findByText("Saved")).toHaveAttribute("role", "status");
    expect(saved()).toEqual([{ skills: {}, settings: { EFFORT: "medium" } }]);
    expect(effort).toBeEnabled();

    now.refuse = "the app is in maintenance";
    pending = holdSave();
    await userEvent.selectOptions(effort, "high");
    expect(effort).toHaveValue("high");
    pending.release();
    await panel.findByText(/the app is in maintenance/);
    expect(effort).toHaveValue("medium");
  });

  it("save a number with its button, and refuse one past the limits", async () => {
    const { saved } = app();
    const panel = await open("settings", "Settings");
    const steps = await panel.findByLabelText("Steps");
    expect(steps).toHaveAttribute("placeholder", "20");
    const save = panel.getByRole("button", { name: "Save Steps" });
    expect(save).toBeDisabled();
    await userEvent.type(steps, "0");
    expect(steps).toHaveAccessibleDescription(/Give at least 1/);
    expect(save).toBeDisabled();
    await userEvent.clear(steps);
    await userEvent.type(steps, "35{Enter}");
    await panel.findByText("Saved");
    expect(saved()).toEqual([{ skills: {}, settings: { STEPS: 35 } }]);
    // An empty field is the default again.
    await userEvent.clear(steps);
    await userEvent.click(save);
    await waitFor(() => {
      expect(saved().at(-1)).toEqual({ skills: {}, settings: {} });
    });
  });
});

it("shows the live limits, and a save changes only its own limit", async () => {
  const { limitsNow } = app({
    limits: { memory_mib: 2048, cpus: 1, disk_gib: null },
  });
  const panel = await open("settings", "Settings");
  const memory = await panel.findByLabelText("Memory (MiB)");
  expect(memory).toHaveValue(1228);
  const cpus = panel.getByLabelText("CPUs");
  await userEvent.clear(cpus);
  await userEvent.type(cpus, "2{Enter}");
  await waitFor(() => {
    expect(limitsNow()).toEqual({ memory_mib: 2048, cpus: 2, disk_gib: null });
  });
  await userEvent.clear(memory);
  await userEvent.type(memory, "850");
  expect(panel.getByRole("alert")).toHaveTextContent(/uses 812 MiB now/);
  await userEvent.click(
    panel.getByRole("button", { name: "Revert Memory (MiB)" }),
  );
  await userEvent.click(panel.getByRole("button", { name: "Save 1228 MiB" }));
  await waitFor(() => {
    expect(limitsNow()).toEqual({ memory_mib: 1228, cpus: 2, disk_gib: null });
  });
});
