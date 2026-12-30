/**
 * TASK-292.41: the machine chat during a reload, during a send and after a
 * reload of the page.
 */
import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import {
  machineChatKeys,
  type HaScopeRequest,
  type MachineEntry,
  type MachineOption,
} from "../../api/machineChat";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const BASE = `/api/agents/${AGENT_ID}/machine`;
const NONE = { entities: [], domains: [] };

const REQUEST: HaScopeRequest = {
  id: `req-${"a".repeat(32)}`,
  state: "open",
  message_id: `post-${"b".repeat(32)}`,
  created_at: "2026-12-10T10:00:00+00:00",
  expires_at: "2027-12-17T10:00:00+00:00",
  decision: null,
  grant_problem: null,
  undos: [],
  kind: "ha_scope",
  title: "HA access request: control 1 entity",
  reason: "I need the hall light.",
  ha: {
    read: NONE,
    control: { entities: ["light.hall"], domains: [] },
    services: { any: false, allow: [] },
  },
  entities: [{ entity_id: "light.hall", name: "Hall", known: true }],
  grant: {
    base_version: 3,
    read_add: NONE,
    control_add: { entities: ["light.hall"], domains: [] },
    services_add: [],
    services_any: { from: false, to: false },
    changes: ["Control: 1 entity"],
  },
};

const OPTIONS: MachineOption[] = [
  {
    key: "depth",
    type: "choice",
    label: "Depth",
    default: "quick",
    choices: [
      { value: "quick", label: "Quick" },
      { value: "deep", label: "Deep" },
    ],
  },
];

const PHOTO = {
  id: "file-1",
  name: "hall.png",
  size: 3,
  content_type: "image/png",
};

interface Chat {
  entries: MachineEntry[];
  requests: HaScopeRequest[];
  options: MachineOption[];
}

function app(chat: Partial<Chat> = {}) {
  const state: Chat = { entries: [], requests: [], options: [], ...chat };
  const agent = makeAgent();
  const api = fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
      return {
        status: 200,
        body: {
          ...agent,
          definition: { ...agent.definition, kind: "machine" },
        },
      };
    if (call.method === "GET" && path === `${BASE}/chat`)
      return {
        status: 200,
        body: { agent_id: AGENT_ID, next_cursor: null, entries: state.entries },
      };
    if (call.method === "GET" && path === `${BASE}/requests`)
      return { status: 200, body: { requests: state.requests } };
    if (call.method === "GET" && path === `${BASE}/options`)
      return { status: 200, body: { options: state.options } };
    if (call.method === "POST" && path.endsWith("/approve"))
      return {
        status: 200,
        body: { grant: REQUEST.grant, grant_problem: null },
      };
    if (call.method === "POST" && path === `${BASE}/files`)
      return { status: 201, body: PHOTO };
    if (call.method === "POST" && path.endsWith("/chat/messages"))
      return {
        status: 202,
        body: { invocation_id: "i1", item_id: "inbox-2", options: {} },
      };
    return undefined;
  });
  return { ...api, state };
}

/**
 * Hold the answer of each request that `held` names, until `release`. The app
 * gets each request at once. `release(true)` loses the answers.
 */
function hold(held: (url: string, init?: RequestInit) => boolean) {
  const real = globalThis.fetch;
  const waiting: ((fail: boolean) => void)[] = [];
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
    const url = input instanceof Request ? input.url : String(input);
    if (!held(url, init)) return real(input, init);
    const answer = real(input, init);
    return new Promise<Response>((resolve, reject) => {
      waiting.push((fail) => {
        if (fail) reject(new TypeError("no network"));
        else resolve(answer);
      });
    });
  });
  return (fail = false) =>
    act(async () => {
      for (const next of waiting.splice(0)) next(fail);
      await Promise.resolve();
    });
}

const entry = (found: HaScopeRequest): MachineEntry => ({
  type: "request",
  cursor: "c1",
  ...found,
  turn: {
    trace_id: null,
    item_id: "inbox-1",
    cause: "operator",
    cause_text: "Operator message",
    started_at: null,
    ended_at: null,
    cost_usd: null,
    model_calls: null,
  },
});

const box = () => screen.getByRole("textbox", { name: "Message" });

const posts = (calls: Call[]) =>
  calls.filter((c) => c.method === "POST" && c.path.endsWith("/chat/messages"));

describe("a customised request card during a reload", () => {
  it("keeps its changes and its Approve button", async () => {
    app({ entries: [entry(REQUEST)], requests: [REQUEST] });
    const { queryClient } = renderApp(`/agents/${AGENT_ID}/chat`);
    const card = within(
      await screen.findByRole("region", { name: "Approval request" }),
    );
    await userEvent.click(card.getByRole("button", { name: "Customise" }));
    const approve = card.getByRole("button", { name: "Approve 1 of 1" });
    await waitFor(() => {
      expect(approve).toBeEnabled();
    });
    const release = hold((url) => url.endsWith("/approve"));
    for (let n = 0; n < 10; n += 1) {
      await act(async () => {
        void queryClient.invalidateQueries({
          queryKey: machineChatKeys.agent(AGENT_ID),
        });
        await Promise.resolve();
      });
      expect(approve).toBeEnabled();
      expect(card.getByRole("list", { name: "Changes" })).toBeVisible();
      expect(card.queryByRole("status")).toBeNull();
    }
    await release();
  });
});

describe("a send of the chat", () => {
  it("keeps the text that the operator typed during the send", async () => {
    const { calls } = app();
    renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByText("Write a message to start.");
    const release = hold(
      (url, init) => url.endsWith("/chat/messages") && init?.method === "POST",
    );
    await userEvent.type(box(), "Open the vent{Enter}");
    // The box is free at once, and the message shows on its way.
    expect(box()).toHaveValue("");
    expect(screen.getByText("Sending…")).toBeVisible();
    await userEvent.type(box(), "and the door");
    await release();
    await waitFor(() => {
      expect(screen.queryByText("Sending…")).toBeNull();
    });
    expect(box()).toHaveValue("and the door");
    expect(posts(calls)).toHaveLength(1);
  });

  const chatPost = (url: string, init?: RequestInit) =>
    url.endsWith("/chat/messages") && init?.method === "POST";

  const sent = (calls: Call[]) =>
    posts(calls).map(
      (c) => c.body as { client_id: string; attachments?: string[] },
    );

  async function open() {
    const view = renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByText("Write a message to start.");
    return view;
  }

  it("sends a message again with the same client ID after a lost answer", async () => {
    const { calls } = app();
    await open();
    const release = hold(chatPost);
    await userEvent.type(box(), "Open the vent{Enter}");
    await release(true);
    await waitFor(() => {
      expect(box()).toHaveValue("Open the vent");
    });
    await userEvent.type(box(), "{Enter}");
    await release();
    await waitFor(() => {
      expect(box()).toHaveValue("");
    });
    // The same text after a send that worked is a new message.
    await userEvent.type(box(), "Open the vent{Enter}");
    await release();
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(3);
    });
    const [first, again, later] = sent(calls).map((body) => body.client_id);
    expect(first).toMatch(/^[0-9a-f]{32}$/);
    expect(again).toBe(first);
    expect(later).not.toBe(first);
  });

  it("keeps the ID and the files of a lost answer across a reload", async () => {
    const { calls } = app();
    const view = await open();
    await userEvent.upload(
      screen.getByTestId("attach-input"),
      new File(["png"], "hall.png", { type: "image/png" }),
    );
    await screen.findByRole("button", { name: "Remove hall.png" });
    const release = hold(chatPost);
    await userEvent.type(box(), "Look at this{Enter}");
    await release(true);
    await waitFor(() => {
      expect(box()).toHaveValue("Look at this");
    });
    view.unmount();
    await open();
    expect(box()).toHaveValue("Look at this");
    expect(
      screen.getByRole("button", { name: "Remove hall.png" }),
    ).toBeVisible();
    await userEvent.type(box(), "{Enter}");
    await release();
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(2);
    });
    const [first, again] = sent(calls);
    expect(again).toEqual(first);
    expect(again?.attachments).toEqual(["file-1"]);
  });

  it("keeps the ID when the page reloads before the answer", async () => {
    const { calls } = app();
    const view = await open();
    const release = hold(chatPost);
    await userEvent.type(box(), "Open the vent{Enter}");
    view.unmount();
    await open();
    await waitFor(() => {
      expect(box()).toHaveValue("Open the vent");
    });
    await userEvent.type(box(), "{Enter}");
    await release();
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(2);
    });
    const [first, again] = sent(calls);
    expect(again?.client_id).toBe(first?.client_id);
  });

  it("puts a failed message into the chat that opened again during the send", async () => {
    const { calls } = app();
    const { router } = await open();
    const release = hold(chatPost);
    await userEvent.type(box(), "Open the vent{Enter}");
    await act(() => router.navigate({ to: "/" }));
    await act(() =>
      router.navigate({
        to: "/agents/$agentId/chat",
        params: { agentId: AGENT_ID },
      }),
    );
    // The first send is on its way: no second one goes before its end.
    await userEvent.type(box(), "and the door{Enter}");
    expect(posts(calls)).toHaveLength(1);
    await release(true);
    await waitFor(() => {
      expect(box()).toHaveValue("Open the vent\nand the door");
    });
  });

  it("forgets the ID of a message that the operator removed", async () => {
    const { calls } = app();
    await open();
    const release = hold(chatPost);
    await userEvent.type(box(), "Open the vent{Enter}");
    await release(true);
    await waitFor(() => {
      expect(box()).toHaveValue("Open the vent");
    });
    await userEvent.clear(box());
    await userEvent.type(box(), "Open the vent{Enter}");
    await release();
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(2);
    });
    const [first, again] = sent(calls);
    expect(again?.client_id).not.toBe(first?.client_id);
  });

  it("puts the failed message before the text typed since", async () => {
    app();
    renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByText("Write a message to start.");
    const release = hold(
      (url, init) => url.endsWith("/chat/messages") && init?.method === "POST",
    );
    await userEvent.type(box(), "Open the vent{Enter}");
    await userEvent.type(box(), "and the door");
    await release(true);
    await waitFor(() => {
      expect(box()).toHaveValue("Open the vent\nand the door");
    });
  });
});

describe("the options of the composer", () => {
  it("survive a reload of the page", async () => {
    const { calls, state } = app({ options: OPTIONS });
    const first = renderApp(`/agents/${AGENT_ID}/chat`);
    await userEvent.click(
      await screen.findByRole("button", { name: /^Depth/ }),
    );
    await userEvent.click(screen.getByRole("menuitemradio", { name: "Deep" }));
    first.unmount();
    const second = renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findByRole("button", { name: "Depth: Deep" }),
    ).toBeVisible();
    fireEvent.change(box(), { target: { value: "go" } });
    await userEvent.type(box(), "{Enter}");
    expect(posts(calls)[0]?.body).toMatchObject({
      options: { depth: "deep" },
    });
    second.unmount();
    // A value that the agent no longer declares does not go.
    state.options = [
      {
        ...(OPTIONS[0] as MachineOption),
        choices: [{ value: "quick", label: "Quick" }],
      } as MachineOption,
    ];
    renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByRole("button", { name: /^Depth/ });
    await userEvent.type(box(), "again{Enter}");
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(2);
    });
    expect(posts(calls)[1]?.body).not.toHaveProperty("options");
  });

  const list = (url: string, init?: RequestInit) =>
    url.endsWith("/machine/options") && (init?.method ?? "GET") === "GET";

  /** A browser that holds a value of an earlier visit. */
  function chosen() {
    window.localStorage.setItem(
      `hagent.options.${AGENT_ID}`,
      JSON.stringify({ depth: "deep" }),
    );
    return app({ options: OPTIONS });
  }

  const send = () => screen.getByRole("button", { name: "Send" });

  it("holds a send until the agent has declared its options", async () => {
    const { calls } = chosen();
    const release = hold(list);
    renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByText("Write a message to start.");
    await userEvent.type(box(), "go{Enter}");
    expect(box()).toHaveValue("go");
    expect(send()).toBeDisabled();
    expect(posts(calls)).toHaveLength(0);
    await release();
    await screen.findByRole("button", { name: "Depth: Deep" });
    await userEvent.type(box(), "{Enter}");
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(1);
    });
    expect(posts(calls)[0]?.body).toMatchObject({ options: { depth: "deep" } });
  });

  it("offers to read the options again after a failure", async () => {
    const { calls } = chosen();
    const release = hold(list);
    renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByText("Write a message to start.");
    await release(true);
    const again = await screen.findByRole("button", { name: "Try again" });
    await userEvent.type(box(), "go{Enter}");
    expect(send()).toBeDisabled();
    expect(posts(calls)).toHaveLength(0);
    await userEvent.click(again);
    await release();
    await screen.findByRole("button", { name: "Depth: Deep" });
    expect(screen.queryByRole("button", { name: "Try again" })).toBeNull();
    await userEvent.type(box(), "{Enter}");
    await waitFor(() => {
      expect(posts(calls)[0]?.body).toMatchObject({
        options: { depth: "deep" },
      });
    });
  });
});

describe("an open request older than the loaded chat", () => {
  it("shows at the top of the chat", async () => {
    app({ entries: [], requests: [REQUEST] });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const top = await screen.findByRole("region", { name: "Older requests" });
    expect(
      within(top).getByRole("region", { name: "Approval request" }),
    ).toBeVisible();
    expect(
      within(top).getByRole("button", { name: "Approve all" }),
    ).toBeVisible();
  });

  it("does not show a loaded card twice", async () => {
    app({ entries: [entry(REQUEST)], requests: [REQUEST] });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findAllByRole("region", { name: "Approval request" }),
    ).toHaveLength(1);
    expect(screen.queryByRole("region", { name: "Older requests" })).toBeNull();
  });
});
