/**
 * TASK-297.1: the choices for the template of a machine, later on the page of the
 * agent: the Skills panel and the Settings panel.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import type { AgentImage, ImageManifest } from "../../api/machineNew";
import type { Agent, MachineTemplate } from "../../api/types";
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
}: { image?: AgentImage | null; template?: MachineTemplate } = {}) {
  const made = makeAgent();
  const now: { agent: Agent; refuse: string | null } = {
    agent: {
      ...made,
      definition: {
        ...made.definition,
        kind: "machine",
        machine: { ...made.definition.machine, ...(template && { template }) },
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
    if (path === `${BASE}/machine/image`)
      return { status: 200, body: { image } };
    return undefined;
  });
  const saved = () =>
    calls
      .filter((c) => c.method === "PUT" && c.path === BASE)
      .map((c) => (c.body as Agent).definition.machine.template);
  return { now, saved };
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

  it.each([null, imageOf(null)])(
    "are not there for an older agent or image",
    async (image) => {
      app({ image });
      const panel = await open("skills", "Skills");
      await panel.findByText(AGENT_SKILLS.none);
      expect(panel.queryByRole("heading", { name: TEXT.skills })).toBeNull();
    },
  );
});

describe("the settings of the template", () => {
  it("save a pick at once and keep the other choices", async () => {
    const { saved } = app({
      template: { skills: { charts: true }, settings: { STEPS: 5 } },
    });
    const panel = await open("settings", "Settings");
    const history = await panel.findByLabelText("Length of the history");
    expect(history).toHaveValue("60000");
    await userEvent.selectOptions(history, "20000");
    await waitFor(() => {
      expect(history).toHaveValue("20000");
    });
    const kept = { skills: { charts: true } };
    expect(saved()).toEqual([
      { ...kept, settings: { STEPS: 5, AGENTD_HISTORY_TOKENS: "20000" } },
    ]);
    const search = panel.getByRole("switch", { name: "Search" });
    await waitFor(() => {
      expect(search).toBeEnabled();
    });
    await userEvent.click(search);
    await waitFor(() => {
      expect(saved().at(-1)?.settings).toMatchObject({ SEARCH: false });
    });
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

  it("save an empty value of a choice", async () => {
    const { saved } = app();
    const panel = await open("settings", "Settings");
    const prefix = await panel.findByLabelText("Prefix");
    await userEvent.selectOptions(prefix, "No prefix");
    await waitFor(() => {
      expect(prefix).toHaveValue("");
    });
    expect(saved()).toEqual([{ skills: {}, settings: { PREFIX: "" } }]);
  });

  it("take a fraction only where the manifest permits it", async () => {
    const { saved } = app();
    const panel = await open("settings", "Settings");
    const tokens = await panel.findByLabelText("Tokens");
    await userEvent.type(tokens, "1200.5{Enter}");
    expect(tokens).toHaveAccessibleDescription(/Give a whole number/);
    expect(panel.getByRole("button", { name: "Save Tokens" })).toBeDisabled();
    await userEvent.type(panel.getByLabelText("Steps"), "1.5{Enter}");
    await panel.findByText("Saved");
    expect(saved()).toEqual([{ skills: {}, settings: { STEPS: 1.5 } }]);
  });

  it("keep a stored model that no catalogue has", async () => {
    app({ template: { skills: {}, settings: { SMALL: "openai/old" } } });
    const panel = await open("settings", "Settings");
    const model = await panel.findByLabelText("Small model");
    expect(model).toHaveValue("openai/old");
  });

  it("tell that an older image has none", async () => {
    app({ image: imageOf(null) });
    const panel = await open("settings", "Settings");
    await panel.findByText(TEXT.noSettings);
  });
});
