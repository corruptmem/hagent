/**
 * The built-in admin agent in the UI (task-31.3): the built-in mark, the
 * "Create the admin agent" action, and "Ask the admin agent" on an agent,
 * a rule and an invocation.
 */
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { Agent } from "../api/types";
import { ADMIN } from "../help";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../test/fakeApi";
import { INV_ID, RULE_ID, makeRule, makeTrace } from "../test/inspectFixtures";
import { renderApp } from "../test/render";

const ADMIN_ID = "d".repeat(32);

const admin: Agent = makeAgent({
  id: ADMIN_ID,
  name: "Admin agent",
  builtin: true,
  builtin_key: "admin",
});

/** A fake API with the test agent and, if `withAdmin`, the admin agent. */
function adminApi(
  withAdmin: boolean,
  extra: (call: Call) => { status: number; body: unknown } | undefined = () =>
    undefined,
) {
  const other = makeAgent();
  return fakeApi((call) => {
    const reply = extra(call);
    if (reply) return reply;
    if (call.method === "GET" && call.path === "/api/agents") {
      const agents = withAdmin ? [other, admin] : [other];
      return {
        status: 200,
        body: { agents: agents.map((a) => ({ ...a, definition: undefined })) },
      };
    }
    if (call.method === "GET" && call.path === `/api/agents/${ADMIN_ID}`) {
      return { status: 200, body: admin };
    }
    if (call.path.startsWith(`/api/agents/${ADMIN_ID}/chat/timeline`)) {
      return {
        status: 200,
        body: {
          agent_id: ADMIN_ID,
          agent_enabled: true,
          next_cursor: null,
          entries: [],
        },
      };
    }
    return undefined;
  });
}

async function askAndReadMessage(): Promise<string> {
  await userEvent.click(await screen.findByRole("link", { name: ADMIN.ask }));
  const box = await screen.findByLabelText("Message");
  return (box as HTMLTextAreaElement).value;
}

describe("admin agent", () => {
  it("marks the built-in agent and links to its chat from the list", async () => {
    adminApi(true);
    renderApp("/agents");
    await screen.findByRole("link", { name: "Admin agent" });
    expect(screen.getByText(ADMIN.builtinMark)).toBeInTheDocument();
    const ask = screen.getByRole("link", { name: ADMIN.ask });
    expect(ask.getAttribute("href")).toContain(`/agents/${ADMIN_ID}/chat`);
    expect(
      screen.queryByRole("button", { name: ADMIN.create }),
    ).not.toBeInTheDocument();
  });

  it("creates the admin agent again when there is none", async () => {
    const api = adminApi(false, (call) =>
      call.method === "POST" && call.path === "/api/agents/builtin/admin"
        ? { status: 201, body: admin }
        : undefined,
    );
    const { router } = renderApp("/agents");
    await userEvent.click(
      await screen.findByRole("button", { name: ADMIN.create }),
    );
    await waitFor(() => {
      expect(api.calls).toContainEqual({
        method: "POST",
        path: "/api/agents/builtin/admin",
        body: {},
      });
    });
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(`/agents/${ADMIN_ID}/chat`);
    });
  });

  it("asks about an agent with the agent as the start of the message", async () => {
    adminApi(true);
    renderApp(`/agents/${AGENT_ID}`);
    const text = await askAndReadMessage();
    await waitFor(() => {
      expect(screen.getByLabelText<HTMLTextAreaElement>("Message").value).toBe(
        `About the agent "Test agent" (ID ${AGENT_ID}):\n\n`,
      );
    });
    expect(text).toContain(AGENT_ID);
  });

  it("asks about a rule", async () => {
    adminApi(true, (call) =>
      call.path === `/api/agents/${AGENT_ID}/rules/${RULE_ID}`
        ? { status: 200, body: makeRule() }
        : call.path.startsWith(`/api/agents/${AGENT_ID}/rules/${RULE_ID}/`)
          ? { status: 200, body: { backtests: [], trials: [], versions: [] } }
          : undefined,
    );
    renderApp(`/inspect/rules/${AGENT_ID}/${RULE_ID}`);
    expect(await askAndReadMessage()).toBe(
      `About the rule ${RULE_ID} of the agent ${AGENT_ID}:\n\n`,
    );
  });

  it("asks about an invocation", async () => {
    adminApi(true, (call) =>
      call.path === `/api/inspect/invocations/${INV_ID}`
        ? { status: 200, body: makeTrace() }
        : undefined,
    );
    renderApp(`/inspect/invocations/${INV_ID}`);
    expect(await askAndReadMessage()).toBe(
      `About the invocation ${INV_ID}:\n\n`,
    );
  });

  it("shows no ask action without an admin agent, or on the admin agent", async () => {
    adminApi(false);
    const view = renderApp(`/agents/${AGENT_ID}`);
    await screen.findByRole("heading", { name: /Test agent/ });
    expect(
      screen.queryByRole("link", { name: ADMIN.ask }),
    ).not.toBeInTheDocument();
    view.unmount();

    adminApi(true);
    renderApp(`/agents/${ADMIN_ID}`);
    await screen.findByRole("heading", { name: /Admin agent/ });
    expect(screen.getByText(ADMIN.builtinMark)).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: ADMIN.ask }),
    ).not.toBeInTheDocument();
  });

  it("ignores an about value that is not an item", async () => {
    adminApi(true);
    renderApp(`/agents/${ADMIN_ID}/chat?about=${encodeURIComponent("x:<b>")}`);
    const box = await screen.findByLabelText("Message");
    expect((box as HTMLTextAreaElement).value).toBe("");
  });
});
