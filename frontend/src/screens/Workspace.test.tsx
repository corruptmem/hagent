import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { WorkspaceListing } from "../api/types";
import { AGENT_ID, DEFAULTS, fakeApi, makeAgent } from "../test/fakeApi";
import { renderApp } from "../test/render";

const LISTING: WorkspaceListing = {
  files: [
    {
      path: "data",
      kind: "dir",
      size: 0,
      modified: "2026-11-20T10:00:00+00:00",
    },
    {
      path: "data/kitchen.csv",
      kind: "file",
      size: 2048,
      modified: "2026-11-20T10:00:00+00:00",
    },
  ],
  count: 2,
  truncated: false,
  used_bytes: 2048,
  quota_bytes: 100 * 1024 * 1024,
  max_entries: 10000,
  quota_mb: 100,
  quota_source: "settings",
};

const WORKSPACE = `/api/agents/${AGENT_ID}/workspace`;

function withWorkspace(listing: WorkspaceListing, workspaceOn = true) {
  return fakeApi((call) => {
    if (call.path === `/api/agents/${AGENT_ID}`) {
      const agent = makeAgent();
      return {
        status: 200,
        body: {
          ...agent,
          definition: {
            ...agent.definition,
            tools: { ...DEFAULTS.tools, workspace: workspaceOn },
          },
        },
      };
    }
    if (call.method === "GET" && call.path === WORKSPACE) {
      return { status: 200, body: listing };
    }
    if (call.method === "DELETE" && call.path.startsWith(WORKSPACE)) {
      return { status: 200, body: { deleted: "x" } };
    }
    return undefined;
  });
}

describe("workspace tab", () => {
  it("lists the files with size and quota", async () => {
    withWorkspace(LISTING);
    renderApp(`/agents/${AGENT_ID}/workspace`);
    const table = await screen.findByRole("table", { name: "Workspace files" });
    expect(within(table).getByText("data/kitchen.csv")).toBeInTheDocument();
    expect(screen.getByText(/In use: 2.0 kB of 100 MiB/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Workspace" })).toHaveClass(
      "active",
    );
    expect(screen.queryByRole("note")).not.toBeInTheDocument();
  });

  it("deletes one file after a confirmation", async () => {
    const api = withWorkspace(LISTING);
    renderApp(`/agents/${AGENT_ID}/workspace`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Delete data/kitchen.csv" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Delete entry" });
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Delete" }),
    );
    expect(
      api.calls.some(
        (c) =>
          c.method === "DELETE" &&
          c.path === `${WORKSPACE}/files/data/kitchen.csv`,
      ),
    ).toBe(true);
  });

  it("clears the workspace after a confirmation", async () => {
    const api = withWorkspace(LISTING);
    renderApp(`/agents/${AGENT_ID}/workspace`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Clear workspace" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Clear workspace" });
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Clear" }),
    );
    expect(
      api.calls.some((c) => c.method === "DELETE" && c.path === WORKSPACE),
    ).toBe(true);
  });

  it("shows an empty workspace and the group-off note", async () => {
    withWorkspace({ ...LISTING, files: [], count: 0, used_bytes: 0 }, false);
    renderApp(`/agents/${AGENT_ID}/workspace`);
    expect(
      await screen.findByText("The workspace is empty."),
    ).toBeInTheDocument();
    expect(await screen.findByRole("note")).toHaveTextContent(
      "workspace tool group of this agent is off",
    );
    expect(
      screen.getByRole("button", { name: "Clear workspace" }),
    ).toBeDisabled();
  });
});
