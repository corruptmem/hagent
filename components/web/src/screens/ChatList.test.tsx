/** TASK-267.3: the agents as a list of chats, and what the person read. */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { ChatSummary } from "../api/chats";
import type { MachineEntry } from "../api/machineChat";
import { AGENT_ID, fakeApi, makeAgent } from "../test/fakeApi";
import { renderApp } from "../test/render";
import { FakeWebSocket } from "../test/setup";

const OTHER = "b".repeat(32);
const THIRD = "c".repeat(32);

/** The width of the window, for the media queries of the UI. */
function width(px: number) {
  vi.stubGlobal("matchMedia", (query: string) => {
    const most = /max-width: (\d+)px/.exec(query)?.[1];
    const least = /min-width: (\d+)px/.exec(query)?.[1];
    return {
      matches:
        (most !== undefined && px <= Number(most)) ||
        (least !== undefined && px >= Number(least)),
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    };
  });
}

function app() {
  const agent = { ...makeAgent(), definition: undefined };
  const state = {
    readTo: 7,
    chats: [
      {
        agent_id: AGENT_ID,
        unread: 0,
        newest: {
          role: "operator",
          text: "Is the hall warm?",
          at: "2026-12-10T08:00:00+00:00",
        },
      },
      {
        agent_id: OTHER,
        unread: 100,
        newest: {
          role: "agent",
          text: "**Done.** The \u202e pump runs.",
          at: "2026-12-10T09:00:00+00:00",
        },
      },
    ] as ChatSummary[],
  };
  const entries: MachineEntry[] = [
    {
      type: "message",
      cursor: "c1",
      id: "m1",
      role: "agent",
      kind: "text",
      text: "Hello",
      state: "final",
      created_at: "2026-12-10T09:00:00+00:00",
      turn: null,
    } as unknown as MachineEntry,
  ];
  const api = fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    if (call.method === "GET" && path === "/api/agents")
      return {
        status: 200,
        body: {
          agents: [
            { ...agent, id: THIRD, name: "Quiet agent", enabled: false },
            agent,
            { ...agent, id: OTHER, name: "Other agent" },
          ],
        },
      };
    if (call.method === "GET" && path === "/api/chats")
      return { status: 200, body: { chats: state.chats } };
    if (call.method === "GET" && path === `/api/agents/${OTHER}`)
      return {
        status: 200,
        body: {
          ...makeAgent(),
          id: OTHER,
          name: "Other agent",
          definition: { ...makeAgent().definition, kind: "machine" },
        },
      };
    if (call.method === "GET" && path === `/api/agents/${OTHER}/machine/chat`)
      return {
        status: 200,
        body: {
          agent_id: OTHER,
          entries,
          next_cursor: null,
          read_to: state.readTo,
        },
      };
    if (path === `/api/agents/${OTHER}/machine/chat/read`) {
      state.chats = state.chats.map((c) => ({ ...c, unread: 0 }));
      return { status: 200, body: { read: true } };
    }
    return undefined;
  });
  const reads = () =>
    api.calls.filter((c) => c.path.endsWith("/chat/read")).map((c) => c.body);
  return { state, api, reads };
}

const list = () => screen.findByRole("list", { name: "Chats" });

describe("the chats of a phone", () => {
  it("shows the newest message and the count, the newest chat first", async () => {
    width(390);
    app();
    renderApp("/agents");
    await screen.findByText(/Is the hall warm/);
    const rows = within(await list()).getAllByRole("listitem");
    expect(
      rows.map((r) => r.querySelector(".chat-link-name")?.textContent),
    ).toEqual(["Other agent", "Test agent", "Quiet agent"]);
    const [other, test, quiet] = rows as [
      HTMLElement,
      HTMLElement,
      HTMLElement,
    ];
    expect(other).toHaveTextContent("99+");
    expect(other).toHaveTextContent("99 or more unread messages");
    // No Markdown mark and no character that turns the text around.
    expect(other.querySelector(".chat-link-text")?.textContent).toMatch(
      /^Done\. The [^\u202e]*pump runs\.$/,
    );
    // Another person can write to the agent too, so the row says "Sent".
    expect(test).toHaveTextContent("Sent: Is the hall warm?");
    expect(test.querySelector(".unread-badge")).toBeNull();
    expect(quiet).toHaveTextContent("No messages yet");
    expect(quiet).toHaveTextContent("Off");
    // One tap: the row is one link.
    expect(within(other).getAllByRole("link")).toHaveLength(1);
  });

  it("has the table of a wide window in a closed section", async () => {
    width(390);
    app();
    renderApp("/agents");
    await list();
    expect(screen.queryByRole("table")).toBeNull();
    await userEvent.click(screen.getByText("Manage agents"));
    expect(await screen.findByRole("table")).toBeVisible();
  });

  it("keeps the list when the newest messages do not load", async () => {
    width(390);
    fakeApi();
    renderApp("/agents");
    expect(
      await within(await list()).findByRole("link", { name: /Test agent/ }),
    ).toBeVisible();
  });

  it("shows the count in the table of a wide window", async () => {
    width(1440);
    app();
    renderApp("/agents");
    expect(await screen.findByText("99+")).toBeVisible();
    expect(screen.queryByRole("list", { name: "Chats" })).toBeNull();
  });

  it("loads the list again after a message and after a read elsewhere", async () => {
    width(390);
    const { state } = app();
    renderApp("/agents");
    await screen.findByText("99+");
    state.chats = state.chats.map((c) => ({ ...c, unread: 3 }));
    act(() => {
      FakeWebSocket.instances[0]?.emit({
        topic: "machine_chat",
        action: "message",
        id: OTHER,
      });
    });
    await waitFor(() => {
      expect(screen.queryByText("99+")).toBeNull();
    });
    state.chats = state.chats.map((c) => ({ ...c, unread: 0 }));
    act(() => {
      FakeWebSocket.instances[0]?.emit({
        topic: "chats",
        action: "read",
        id: OTHER,
      });
    });
    await waitFor(() => {
      expect(document.querySelector(".unread-badge")).toBeNull();
    });
  });
});

describe("what the person read", () => {
  it("goes to the app once, and the list shows no count", async () => {
    width(390);
    const { reads } = app();
    renderApp("/agents");
    await userEvent.click(
      await screen.findByRole("link", { name: /Other agent/ }),
    );
    await waitFor(() => {
      expect(reads()).toEqual([{ to: 7 }]);
    });
  });

  it("goes for each agent, also when the next number is lower", async () => {
    width(1440);
    const machine = { ...makeAgent().definition, kind: "machine" };
    // The numbers of all chats grow together.
    const numbers = new Map([
      [AGENT_ID, 57],
      [OTHER, 40],
    ]);
    const { calls } = fakeApi((call) => {
      const path = call.path.split("?")[0] ?? "";
      for (const [id, to] of numbers) {
        if (path === `/api/agents/${id}`)
          return {
            status: 200,
            body: { ...makeAgent(), id, name: id, definition: machine },
          };
        if (path === `/api/agents/${id}/machine/chat`)
          return {
            status: 200,
            body: { agent_id: id, entries: [], next_cursor: null, read_to: to },
          };
        if (path === `/api/agents/${id}/machine/chat/read`)
          return { status: 200, body: { read: true } };
      }
      return undefined;
    });
    const reads = () =>
      calls.filter((c) => c.path.endsWith("/chat/read")).map((c) => c.body);
    const { router } = renderApp(`/agents/${AGENT_ID}/chat`);
    await waitFor(() => {
      expect(reads()).toEqual([{ to: 57 }]);
    });
    await act(() =>
      router.navigate({
        to: "/agents/$agentId/chat",
        params: { agentId: OTHER },
        search: {},
      }),
    );
    await waitFor(() => {
      expect(reads()).toEqual([{ to: 57 }, { to: 40 }]);
    });
  });

  it("does not go while the page is hidden", async () => {
    width(390);
    const { reads } = app();
    const visible = vi
      .spyOn(document, "visibilityState", "get")
      .mockReturnValue("hidden");
    renderApp(`/agents/${OTHER}/chat`);
    await screen.findByText("Hello");
    await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(reads()).toEqual([]);
    visible.mockReturnValue("visible");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await waitFor(() => {
      expect(reads()).toEqual([{ to: 7 }]);
    });
    visible.mockRestore();
  });

  it("does not go while a panel covers the chat", async () => {
    width(390);
    const { reads } = app();
    renderApp(`/agents/${OTHER}/chat?view=status`);
    const close = await screen.findByRole("button", { name: "Close panel" });
    await act(() => new Promise((resolve) => setTimeout(resolve, 50)));
    expect(reads()).toEqual([]);
    await userEvent.click(close);
    await waitFor(() => {
      expect(reads()).toEqual([{ to: 7 }]);
    });
  });
});
