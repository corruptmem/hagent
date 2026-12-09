/**
 * TASK-210.7: the Code tab of a machine agent shows its machine: the
 * versions with their disk use, the revert with the option of the broken
 * version at /mnt/broken, the delete and the removal of /mnt/broken.
 */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import type { MachineVersions } from "./MachineScreen";

const BASE = `/api/agents/${AGENT_ID}/machine`;

/** Item `i` of a list of elements; fail when it is not there. */
function at(list: HTMLElement[], i: number): HTMLElement {
  const found = list[i];
  if (!found) throw new Error(`no element at ${String(i)}`);
  return found;
}

function versions(mounted: string | null): MachineVersions {
  return {
    disk_used_bytes: 2_000_000_000,
    disk_cap_bytes: 10_000_000_000,
    broken_mounted: mounted,
    versions: [
      {
        id: "broken-20261209t120500z-bbbbbb",
        time: "2026-12-09T12:05:00+00:00",
        label: "before the revert",
        reason: "before_revert",
        bytes: 16384,
        broken: true,
        mounted: mounted === "broken-20261209t120500z-bbbbbb",
      },
      {
        id: "agent-20261209t120000z-aaaaaa",
        time: "2026-12-09T12:00:00+00:00",
        label: "before the new pipeline",
        reason: "agent",
        bytes: 2_000_000_000,
        broken: false,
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
      return { status: 200, body: versions(mounted) };
    if (call.method === "POST" && path.endsWith("/revert")) return revertAnswer;
    if (call.method === "DELETE") return { status: 200, body: null };
    return undefined;
  });
}

describe("the machine screen (TASK-210.7)", () => {
  it("lists the versions and their disk use", async () => {
    machineApp();
    renderApp(`/agents/${AGENT_ID}/code`);
    const table = await screen.findByRole("table", {
      name: "Machine versions",
    });
    expect(within(table).getByText("before the new pipeline")).toBeVisible();
    expect(within(table).getByText("Before revert")).toBeVisible();
    expect(
      screen.getByText(/Disk use: 2.0 GB of 10.0 GB \(20%\)/),
    ).toBeVisible();
    const exportLink = at(
      within(table).getAllByRole("link", { name: "Export" }),
      1,
    );
    expect(exportLink).toHaveAttribute(
      "href",
      expect.stringContaining(
        `${BASE}/versions/agent-20261209t120000z-aaaaaa/export`,
      ),
    );
  });

  it("reverts with the broken version at /mnt/broken", async () => {
    const { calls } = machineApp();
    renderApp(`/agents/${AGENT_ID}/code`);
    const table = await screen.findByRole("table", {
      name: "Machine versions",
    });
    await userEvent.click(
      at(within(table).getAllByRole("button", { name: "Revert" }), 1),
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
    renderApp(`/agents/${AGENT_ID}/code`);
    const table = await screen.findByRole("table", {
      name: "Machine versions",
    });
    await userEvent.click(
      at(within(table).getAllByRole("button", { name: "Revert" }), 1),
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
    renderApp(`/agents/${AGENT_ID}/code`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Remove /mnt/broken" }),
    );
    expect(
      calls.some((c) => c.method === "DELETE" && c.path === `${BASE}/broken`),
    ).toBe(true);
    const table = screen.getByRole("table", { name: "Machine versions" });
    await userEvent.click(
      at(within(table).getAllByRole("button", { name: "Delete" }), 0),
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
    renderApp(`/agents/${AGENT_ID}/code`);
    const table = await screen.findByRole("table", {
      name: "Machine versions",
    });
    await userEvent.click(
      at(within(table).getAllByRole("button", { name: "Revert" }), 1),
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
    renderApp(`/agents/${AGENT_ID}/code`);
    const table = await screen.findByRole("table", {
      name: "Machine versions",
    });
    const open = () =>
      userEvent.click(
        at(within(table).getAllByRole("button", { name: "Revert" }), 1),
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
});
