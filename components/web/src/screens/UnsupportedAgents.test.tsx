import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { UnsupportedAgent } from "../api/types";
import { UNSUPPORTED_TEXT } from "../help";
import { fakeApi, makeAgent } from "../test/fakeApi";
import { renderApp } from "../test/render";

const OLD: UnsupportedAgent = {
  id: "d".repeat(32),
  name: "Old heating",
  kind: "pipeline",
  version: 4,
  reason: "kind",
  problem: "this release has no harness for the kind 'pipeline'",
  restore_version: null,
};
const BROKEN: UnsupportedAgent = {
  id: "e".repeat(32),
  name: "Broken",
  kind: "machine",
  version: 3,
  reason: "definition",
  problem: "instructions: Input should be a valid string",
  restore_version: 2,
};

/** The API with these agents. A delete and a restore take one away. */
function withUnsupported(rows: UnsupportedAgent[], agents = [makeAgent()]) {
  let left = rows;
  return fakeApi((call) => {
    if (call.method === "GET" && call.path === "/api/agents") {
      return { status: 200, body: { agents, unsupported: left } };
    }
    const id = call.path.split("/")[3] ?? "";
    if (call.method === "DELETE" || call.path.endsWith("/restore")) {
      left = left.filter((a) => a.id !== id);
      return { status: 200, body: { deleted: true } };
    }
    return undefined;
  });
}

const row = async (name: string) => {
  const list = await screen.findByRole("list", {
    name: UNSUPPORTED_TEXT.title,
  });
  const found = within(list)
    .getAllByRole("listitem")
    .find((li) => li.textContent.includes(name));
  if (!found) throw new Error(`no row of ${name}`);
  return within(found);
};

describe("agents that hagent cannot run (TASK-292.23)", () => {
  it("shows nothing when hagent can run each agent", async () => {
    withUnsupported([]);
    renderApp("/agents");
    await screen.findByRole("table", { name: "Agents" });
    expect(screen.queryByText(UNSUPPORTED_TEXT.title)).toBeNull();
  });

  it("shows each one with its reason, an export and a delete", async () => {
    const api = withUnsupported([OLD, BROKEN]);
    renderApp("/agents");
    const old = await row("Old heating");
    old.getByText(OLD.problem);
    expect(
      old.getByRole("link", { name: "Export Old heating" }),
    ).toHaveAttribute("href", `/api/agents/${OLD.id}/export`);
    // No version of a removed kind can run.
    expect(old.queryByRole("button", { name: /^Restore/ })).toBeNull();
    await userEvent.click(
      old.getByRole("button", { name: "Delete Old heating" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Delete agent" });
    expect(dialog).toHaveTextContent("Old heating");
    expect(api.calls.some((c) => c.method === "DELETE")).toBe(false);
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Delete agent" }),
    );
    await waitFor(() => {
      expect(screen.queryByText("Old heating")).toBeNull();
    });
    expect(api.calls).toContainEqual({
      method: "DELETE",
      path: `/api/agents/${OLD.id}`,
      body: undefined,
    });
    await row("Broken");
  });

  it("restores the newest version that loads", async () => {
    const api = withUnsupported([BROKEN]);
    renderApp("/agents");
    const broken = await row("Broken");
    await userEvent.click(
      broken.getByRole("button", { name: "Restore version 2 of Broken" }),
    );
    await waitFor(() => {
      expect(screen.queryByText("Broken")).toBeNull();
    });
    expect(api.calls).toContainEqual({
      method: "POST",
      path: `/api/agents/${BROKEN.id}/versions/2/restore`,
      body: { base_version: 3 },
    });
  });

  it("shows them also when no other agent exists", async () => {
    withUnsupported([OLD], []);
    renderApp("/agents");
    await row("Old heating");
  });
});
