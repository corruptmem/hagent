import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { Agent } from "../api/types";
import { SUB_AGENTS } from "../help";
import { AGENT_ID, fakeApi, makeAgent } from "../test/fakeApi";
import { renderApp } from "../test/render";

describe("agents list", () => {
  it("lists the agents and turns one off", async () => {
    const api = fakeApi((call) =>
      call.method === "PUT"
        ? { status: 200, body: makeAgent({ enabled: false }) }
        : undefined,
    );
    renderApp("/agents");
    const link = await screen.findByRole("link", { name: "Test agent" });
    // The name opens the chat of the agent (task-56).
    expect(link).toHaveAttribute("href", `/agents/${AGENT_ID}/chat`);
    await userEvent.click(screen.getByLabelText("Enabled: Test agent"));
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "PUT",
        path: `/api/agents/${AGENT_ID}/enabled`,
        body: { enabled: false },
      });
    });
  });

  it("shows the later of the definition change and the code commit in Changed", async () => {
    const commitAt = "2026-11-20T09:30:00+00:00";
    fakeApi((call) =>
      call.method === "GET" && call.path === "/api/agents"
        ? {
            status: 200,
            body: {
              agents: [
                {
                  ...makeAgent(),
                  definition: undefined,
                  changed_at: commitAt,
                  code_commit: { sha: "a".repeat(40), at: commitAt },
                },
              ],
            },
          }
        : undefined,
    );
    const { container } = renderApp("/agents");
    await screen.findByRole("link", { name: "Test agent" });
    expect(container.querySelector(`time[datetime="${commitAt}"]`)).not.toBe(
      null,
    );
  });

  it("asks what to do with the private store before it deletes", async () => {
    const api = fakeApi((call) =>
      call.method === "DELETE"
        ? { status: 200, body: { deleted: true, private_store: "keep" } }
        : undefined,
    );
    renderApp("/agents");
    await userEvent.click(
      await screen.findByRole("button", { name: "Delete" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Delete agent" });
    expect(dialog).toHaveTextContent("test_agent_private");
    expect(api.calls.some((c) => c.method === "DELETE")).toBe(false);
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Delete agent, keep store" }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "DELETE",
        path: `/api/agents/${AGENT_ID}?private_store=keep`,
        body: undefined,
      });
    });
  });

  it("copies an agent and opens the copy", async () => {
    const copyId = "c".repeat(32);
    const api = fakeApi((call) => {
      if (call.method === "POST" && call.path.endsWith("/copy")) {
        return {
          status: 201,
          body: makeAgent({ id: copyId, name: "Test agent (copy)" }),
        };
      }
      if (call.path === `/api/agents/${copyId}`) {
        return {
          status: 200,
          body: makeAgent({ id: copyId, name: "Test agent (copy)" }),
        };
      }
      return undefined;
    });
    const { router } = renderApp("/agents");
    await userEvent.click(await screen.findByRole("button", { name: "Copy" }));
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${copyId}/chat`);
    });
    expect(
      api.calls.some((c) => c.path === `/api/agents/${AGENT_ID}/copy`),
    ).toBe(true);
  });

  it("shows the sub-agents of an agent as a tree", async () => {
    const childId = "d".repeat(32);
    const grandchildId = "e".repeat(32);
    const summary = (change: Partial<Agent>) => ({
      ...makeAgent(change),
      definition: undefined,
    });
    fakeApi((call) =>
      call.method === "GET" && call.path === "/api/agents"
        ? {
            status: 200,
            body: {
              agents: [
                summary({}),
                summary({
                  id: childId,
                  name: "Helper",
                  parent_agent_id: AGENT_ID,
                  enabled: false,
                }),
                summary({
                  id: grandchildId,
                  name: "Deep helper",
                  parent_agent_id: childId,
                }),
              ],
            },
          }
        : undefined,
    );
    renderApp("/agents");
    const tree = await screen.findByRole("list", {
      name: SUB_AGENTS.treeLabel("Test agent"),
    });
    const child = within(tree).getByRole("link", { name: "Helper" });
    expect(child).toHaveAttribute("href", `/agents/${childId}/chat`);
    expect(within(tree).getAllByText(SUB_AGENTS.mark)).toHaveLength(2);
    expect(within(tree).getByText(SUB_AGENTS.off)).toBeInTheDocument();
    const nested = within(tree).getByRole("list", {
      name: SUB_AGENTS.treeLabel("Helper"),
    });
    expect(
      within(nested).getByRole("link", { name: "Deep helper" }),
    ).toHaveAttribute("href", `/agents/${grandchildId}/chat`);
    // Sub-agents have no row of their own: one switch, for the parent.
    expect(screen.getAllByRole("checkbox")).toHaveLength(1);
  });
});
