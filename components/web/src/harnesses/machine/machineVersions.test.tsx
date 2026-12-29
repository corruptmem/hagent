/**
 * TASK-210.7: the /versions panel of a machine agent shows its machine:
 * the versions with their disk use, the revert with the option of the
 * broken version at /mnt/broken, the delete and the removal of
 * /mnt/broken. TASK-231.10 moved them from the Code tab to the panel.
 */
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import {
  AGENT_ID,
  fakeApi,
  makeAgent,
  MODEL_CATALOGUE,
} from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import type { MachineVersions } from "./MachineVersions";

const BASE = `/api/agents/${AGENT_ID}/machine`;
const PANEL = `/agents/${AGENT_ID}/chat?view=versions`;

/** Item `i` of a list of elements; fail when it is not there. */
function at(list: HTMLElement[], i: number): HTMLElement {
  const found = list[i];
  if (!found) throw new Error(`no element at ${String(i)}`);
  return found;
}

function versions(
  mounted: string | null,
  capFull = false,
  oldLayout = false,
): MachineVersions {
  return {
    disk_used_bytes: 2_000_000_000,
    disk_cap_bytes: 10_000_000_000,
    disk_kept_bytes: capFull ? 10_000_000_000 : 16384,
    cap_full: capFull,
    broken_mounted: mounted,
    versions: [
      {
        id: "broken-20261209t120500z-bbbbbb",
        time: "2026-12-09T12:05:00+00:00",
        label: "before the revert",
        reason: "before_revert",
        bytes: 16384,
        broken: true,
        revert_error: oldLayout ? "old_layout" : null,
        mounted: mounted === "broken-20261209t120500z-bbbbbb",
      },
      {
        id: "agent-20261209t120000z-aaaaaa",
        time: "2026-12-09T12:00:00+00:00",
        label: "before the new pipeline",
        reason: "agent",
        bytes: 2_000_000_000,
        broken: false,
        revert_error: null,
        mounted: false,
      },
    ],
  };
}

function machineApp(
  mounted: string | null = null,
  revertAnswer: { status: number; body: unknown } = {
    status: 200,
    body: {
      version: "agent-20261209t120000z-aaaaaa",
      broken_version: "broken-20261209t130000z-cccccc",
      broken_mounted: true,
      started: true,
    },
  },
  capFull = false,
  oldLayout = false,
) {
  const agent = makeAgent();
  return fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
      return {
        status: 200,
        body: {
          ...agent,
          definition: { ...agent.definition, kind: "machine" },
        },
      };
    if (call.method === "GET" && path === `${BASE}/versions`)
      return { status: 200, body: versions(mounted, capFull, oldLayout) };
    if (call.method === "POST" && path.endsWith("/revert")) return revertAnswer;
    if (call.method === "DELETE") return { status: 200, body: null };
    return undefined;
  });
}

describe("the /versions panel (TASK-210.7, TASK-231.10)", () => {
  it("lists the versions and their disk use", async () => {
    machineApp();
    renderApp(PANEL);
    const list = await screen.findByRole("list", {
      name: "Machine versions",
    });
    expect(
      within(list).getByText("before the new pipeline · 2.0 GB own data"),
    ).toBeVisible();
    expect(within(list).getByText("Before revert")).toBeVisible();
    expect(
      screen.getByText(/Disk use: 2.0 GB of 10.0 GB \(20%\)/),
    ).toBeVisible();
    const exportLink = at(
      within(list).getAllByRole("link", { name: "Export" }),
      1,
    );
    expect(exportLink).toHaveAttribute(
      "href",
      expect.stringContaining(
        `${BASE}/versions/agent-20261209t120000z-aaaaaa/export`,
      ),
    );
  });

  it("offers only export and delete for an old layout", async () => {
    machineApp(null, undefined, false, true);
    renderApp(PANEL);
    const list = await screen.findByRole("list", { name: "Machine versions" });
    const old = within(at(within(list).getAllByRole("listitem"), 0));
    expect(old.getByText(/Old machine layout/)).toBeVisible();
    expect(old.queryByRole("button", { name: "Revert" })).toBeNull();
    expect(old.getByRole("link", { name: "Export" })).toBeVisible();
    expect(old.getByRole("button", { name: "Delete" })).toBeVisible();
    expect(
      within(list).getAllByRole("button", { name: "Revert" }),
    ).toHaveLength(1);
  });

  it("names the cause when no new version fits (TASK-237)", async () => {
    machineApp(null, undefined, true);
    renderApp(PANEL);
    expect(
      (await screen.findByText(/^No new version fits/)).closest("p"),
    ).toHaveTextContent(
      "Cap full No new version fits: 10.0 GB are versions that the cap keeps. Delete definition-change or broken versions to make room.",
    );
  });

  it("shows no cap line while a new version fits", async () => {
    machineApp();
    renderApp(PANEL);
    await screen.findByRole("list", { name: "Machine versions" });
    expect(screen.queryByText(/Cap full/)).toBeNull();
  });

  it("reverts with the broken version at /mnt/broken", async () => {
    const { calls } = machineApp();
    renderApp(PANEL);
    const list = await screen.findByRole("list", {
      name: "Machine versions",
    });
    await userEvent.click(
      at(within(list).getAllByRole("button", { name: "Revert" }), 1),
    );
    const dialog = screen.getByRole("dialog", { name: "Revert the machine" });
    expect(within(dialog).getByRole("checkbox")).toBeChecked();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Revert" }),
    );
    const post = calls.find((c) => c.method === "POST");
    expect(post?.path).toBe(
      `${BASE}/versions/agent-20261209t120000z-aaaaaa/revert`,
    );
    expect(post?.body).toEqual({ mount_broken: true });
    expect(await screen.findByText(/^Reverted to/)).toHaveTextContent(
      /read-only at \/mnt\/broken/,
    );
  });

  it("reverts without /mnt/broken when the operator clears the box", async () => {
    const { calls } = machineApp();
    renderApp(PANEL);
    const list = await screen.findByRole("list", {
      name: "Machine versions",
    });
    await userEvent.click(
      at(within(list).getAllByRole("button", { name: "Revert" }), 1),
    );
    const dialog = screen.getByRole("dialog", { name: "Revert the machine" });
    await userEvent.click(within(dialog).getByRole("checkbox"));
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Revert" }),
    );
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      mount_broken: false,
    });
  });

  it("removes /mnt/broken and deletes a version", async () => {
    const { calls } = machineApp("broken-20261209t120500z-bbbbbb");
    renderApp(PANEL);
    await userEvent.click(
      await screen.findByRole("button", { name: "Remove /mnt/broken" }),
    );
    expect(
      calls.some((c) => c.method === "DELETE" && c.path === `${BASE}/broken`),
    ).toBe(true);
    const list = screen.getByRole("list", { name: "Machine versions" });
    await userEvent.click(
      at(within(list).getAllByRole("button", { name: "Delete" }), 0),
    );
    const dialog = screen.getByRole("dialog", { name: "Delete the version" });
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Delete" }),
    );
    expect(
      calls.some(
        (c) =>
          c.method === "DELETE" &&
          c.path === `${BASE}/versions/broken-20261209t120500z-bbbbbb`,
      ),
    ).toBe(true);
  });

  it("says when /mnt/broken did not come up after a revert", async () => {
    machineApp(null, {
      status: 200,
      body: {
        version: "agent-20261209t120000z-aaaaaa",
        broken_version: "broken-20261209t130000z-cccccc",
        broken_mounted: false,
        started: true,
      },
    });
    renderApp(PANEL);
    const list = await screen.findByRole("list", {
      name: "Machine versions",
    });
    await userEvent.click(
      at(within(list).getAllByRole("button", { name: "Revert" }), 1),
    );
    const dialog = screen.getByRole("dialog", { name: "Revert the machine" });
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Revert" }),
    );
    expect(await screen.findByText(/^Reverted to/)).toHaveTextContent(
      /could not show it at \/mnt\/broken/,
    );
  });

  it("shows no old error when the revert dialog opens again", async () => {
    machineApp(null, {
      status: 502,
      body: { error: { code: "incus_error", message: "restore failed" } },
    });
    renderApp(PANEL);
    const list = await screen.findByRole("list", {
      name: "Machine versions",
    });
    const open = () =>
      userEvent.click(
        at(within(list).getAllByRole("button", { name: "Revert" }), 1),
      );
    await open();
    let dialog = screen.getByRole("dialog", { name: "Revert the machine" });
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Revert" }),
    );
    expect(await within(dialog).findByText(/restore failed/)).toBeVisible();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Cancel" }),
    );
    await open();
    dialog = screen.getByRole("dialog", { name: "Revert the machine" });
    expect(within(dialog).queryByText(/restore failed/)).toBeNull();
  });

  it("shows the chat model and saves a new one (TASK-210.13)", async () => {
    const agent = makeAgent();
    const machine = {
      ...agent,
      definition: { ...agent.definition, kind: "machine" },
    };
    // The agent as the app stores it: a save changes it.
    let current: unknown = machine;
    const { calls } = fakeApi((call) => {
      const path = call.path.split("?")[0] ?? "";
      if (path === `/api/agents/${AGENT_ID}` && call.method === "GET")
        return { status: 200, body: current };
      if (path === `/api/agents/${AGENT_ID}` && call.method === "PUT") {
        current = {
          ...machine,
          version: machine.version + 1,
          definition: (call.body as { definition: unknown }).definition,
        };
        return { status: 200, body: current };
      }
      if (call.method === "GET" && path === `${BASE}/versions`)
        return { status: 200, body: versions(null) };
      return undefined;
    });
    renderApp(PANEL);
    const panel = (await screen.findByRole("heading", { name: "Chat model" }))
      .parentElement as HTMLElement;
    const chat = machine.definition.models.chat;
    expect(panel).toHaveTextContent(`${chat.provider} / ${chat.model}`);
    await userEvent.click(
      within(panel).getByRole("button", { name: "Change" }),
    );
    const list = await within(panel).findByRole("list", { name: "Models" });
    // A model with no known price cannot run: the list leaves it out.
    expect(within(list).queryByText("gpt-6-luna")).toBeNull();
    await userEvent.click(
      within(list).getByRole("button", { name: /gpt-6\.2-sol/ }),
    );
    expect(
      await within(panel).findByText("openai / gpt-6.2-sol"),
    ).toBeVisible();
    const put = calls.find((c) => c.method === "PUT")?.body as {
      definition: typeof machine.definition;
      base_version: number;
    };
    expect(put.base_version).toBe(machine.version);
    expect(put.definition).toEqual({
      ...machine.definition,
      models: {
        ...machine.definition.models,
        chat: { provider: "openai", model: "gpt-6.2-sol" },
      },
    });
  });

  it("shows a model with no key as not usable (TASK-229)", async () => {
    const agent = makeAgent();
    const sol = MODEL_CATALOGUE.models[0];
    if (!sol) throw new Error("no model");
    const machine = {
      ...agent,
      definition: {
        ...agent.definition,
        kind: "machine",
        models: {
          ...agent.definition.models,
          chat: { provider: "openai", model: "gpt-6.2-sol" },
        },
      },
    };
    const catalogue = {
      ...MODEL_CATALOGUE,
      total: 2,
      models: [
        { ...sol, has_key: false },
        { ...sol, model: "gpt-6-mars", has_key: false, note: null },
      ],
    };
    const { calls } = fakeApi((call) => {
      const path = call.path.split("?")[0] ?? "";
      if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
        return { status: 200, body: machine };
      if (call.method === "GET" && path === `${BASE}/versions`)
        return { status: 200, body: versions(null) };
      if (call.method === "GET" && path === "/api/models/catalogue")
        return { status: 200, body: catalogue };
      return undefined;
    });
    renderApp(PANEL);
    const panel = (await screen.findByRole("heading", { name: "Chat model" }))
      .parentElement as HTMLElement;
    // The current model stays visible, with its key state.
    expect(await within(panel).findByText("No key")).toBeVisible();
    expect(panel).toHaveTextContent("openai / gpt-6.2-sol");
    await userEvent.click(
      within(panel).getByRole("button", { name: "Change" }),
    );
    const list = await within(panel).findByRole("list", { name: "Models" });
    const mars = await within(list).findByRole("button", {
      name: /gpt-6-mars/,
    });
    expect(mars).toBeDisabled();
    expect(mars).toHaveTextContent("No key · openai");
    const current = within(list).getByRole("button", { name: /gpt-6.2-sol/ });
    expect(current).toHaveAttribute("aria-pressed", "true");
    expect(current).toHaveTextContent("No key");
    await userEvent.click(mars);
    expect(calls.some((c) => c.method === "PUT")).toBe(false);
  });

  it("shows the error of a failed catalogue request (TASK-210.13)", async () => {
    const agent = makeAgent();
    fakeApi((call) => {
      const path = call.path.split("?")[0] ?? "";
      if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
        return {
          status: 200,
          body: {
            ...agent,
            definition: { ...agent.definition, kind: "machine" },
          },
        };
      if (call.method === "GET" && path === `${BASE}/versions`)
        return { status: 200, body: versions(null) };
      if (call.method === "GET" && path === "/api/models/catalogue")
        return {
          status: 502,
          body: {
            error: { code: "provider_error", message: "catalogue down" },
          },
        };
      return undefined;
    });
    renderApp(PANEL);
    const panel = (await screen.findByRole("heading", { name: "Chat model" }))
      .parentElement as HTMLElement;
    await userEvent.click(
      within(panel).getByRole("button", { name: "Change" }),
    );
    expect(await within(panel).findByRole("alert")).toHaveTextContent(
      "catalogue down",
    );
    expect(within(panel).queryByText("No allowed model matches.")).toBeNull();
  });

  it("keeps the versions inside the panel at phone width", () => {
    // jsdom has no layout. The grid column must not grow to the
    // min-content width of its content (headless Chrome check in
    // TASK-210.13 and TASK-231.10).
    const css = readFileSync(
      join(import.meta.dirname, "../../styles.css"),
      "utf8",
    );
    const rule = /\.machine-screen\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
    expect(rule).toMatch(/grid-template-columns:\s*minmax\(0,\s*1fr\)/);
  });
});
