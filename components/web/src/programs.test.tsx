/** TASK-274: the connected programs in the settings, the chat, the inbox and the
 * list of chats. */
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MachineEntry, MachineMessageEntry } from "./api/machineChat";
import type { ConnectedProgram, Proposal } from "./api/programs";
import { activityOf, blocksOf } from "./harnesses/machine/entries";
import { AGENT_ID, fakeApi, makeAgent } from "./test/fakeApi";
import { renderApp } from "./test/render";
import { settingsBody } from "./test/settings";
import { FakeWebSocket } from "./test/setup";

const GONE = "d".repeat(32);
const TOKEN = "hagent_pat_secret";
const PAGE = "/settings/general/programs";

const program = (more: Partial<ConnectedProgram> = {}): ConnectedProgram => ({
  id: "1".repeat(32),
  kind: "oauth",
  name: "Claude Code",
  client_id: null,
  user_id: "u1",
  user_name: "Ann",
  agents: [AGENT_ID],
  permissions: ["message", "read"],
  created_at: "2026-12-10T08:00:00+00:00",
  expires_at: "2027-06-10T08:00:00+00:00",
  used_at: null,
  ...more,
});

function app(programs: ConnectedProgram[], available = true) {
  const state = { programs };
  const api = fakeApi((call) => {
    if (call.path === "/api/settings")
      return { status: 200, body: settingsBody({}) };
    if (call.method === "GET" && call.path === "/api/programs")
      return { status: 200, body: { available, programs: state.programs } };
    if (call.method === "POST" && call.path === "/api/programs/tokens")
      return { status: 201, body: { program: program(), token: TOKEN } };
    if (call.method === "PATCH")
      return { status: 200, body: { program: program() } };
    if (call.method === "DELETE") {
      state.programs = [];
      return { status: 200, body: {} };
    }
    return undefined;
  });
  const sent = (method: string) => api.calls.filter((c) => c.method === method);
  return { ...api, state, sent };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Settings > Connected programs", () => {
  it("shows each program, and an event loads the list again", async () => {
    const { state } = app([
      program(),
      program({
        id: "2".repeat(32),
        kind: "token",
        name: "Job \u202e<b>x</b>",
        agents: [GONE],
        expires_at: null,
      }),
    ]);
    renderApp(PAGE);
    const list = await screen.findByRole("list", {
      name: "Connected programs",
    });
    const rows = within(list).getAllByText("Connected by");
    expect(rows).toHaveLength(2);
    expect(within(list).getByText("Claude Code")).toBeVisible();
    expect(await within(list).findByText(makeAgent().name)).toBeVisible();
    // A name is plain text, and a hidden character shows as its code.
    expect(within(list).getByText("Job ⟨U+202E⟩<b>x</b>")).toBeVisible();
    expect(within(list).getByText("Token")).toBeVisible();
    expect(within(list).getByText("No agent")).toBeVisible();
    expect(within(list).getByText(/No end/)).toBeVisible();
    expect(
      screen.getByText(
        `claude mcp add --transport http hagent ${window.location.origin}/mcp`,
      ),
    ).toBeVisible();
    expect(screen.getByText("claude mcp login hagent")).toBeVisible();
    expect(
      screen.getByText(`${window.location.origin}/llms.txt`),
    ).toBeVisible();

    state.programs = [program({ name: "New program" })];
    act(() => {
      FakeWebSocket.instances.at(-1)?.emit({
        topic: "programs",
        action: "updated",
        id: "programs",
      });
    });
    expect(await screen.findByText("New program")).toBeVisible();
  });

  it("shows only one line with the login off", async () => {
    app([], false);
    renderApp(PAGE);
    expect(await screen.findByText(/^The login is off\./)).toBeVisible();
    expect(screen.queryByRole("button", { name: "New token" })).toBeNull();
    expect(screen.queryByText(/claude mcp add/)).toBeNull();
    expect(screen.queryByText(/llms\.txt/)).toBeNull();
  });

  it("disconnects only after a confirmation, and keeps the focus", async () => {
    const { sent } = app([program()]);
    renderApp(PAGE);
    const button = await screen.findByRole("button", {
      name: "Disconnect Claude Code",
    });
    await userEvent.click(button);
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByText(/takes back its messages that wait/)).toBeVisible();
    expect(sent("DELETE")).toEqual([]);
    await userEvent.click(dialog.getByRole("button", { name: "Cancel" }));
    expect(sent("DELETE")).toEqual([]);
    await userEvent.click(button);
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: "Disconnect",
      }),
    );
    const said = await screen.findByText("Claude Code is disconnected.");
    expect(said).toHaveFocus();
    expect(sent("DELETE").map((c) => c.path)).toEqual([
      `/api/programs/${"1".repeat(32)}`,
    ]);
    expect(screen.getByText("No program is connected.")).toBeVisible();
  });

  it("changes the rights and leaves out a deleted agent", async () => {
    const { sent } = app([program({ agents: [AGENT_ID, GONE] })]);
    renderApp(PAGE);
    await userEvent.click(
      await screen.findByRole("button", { name: "Change Claude Code" }),
    );
    const dialog = within(screen.getByRole("dialog"));
    const save = dialog.getByRole("button", { name: "Save" });
    const agent = await dialog.findByRole("checkbox", {
      name: makeAgent().name,
    });
    // The app refuses an access with no agent.
    await userEvent.click(agent);
    expect(save).toBeDisabled();
    await userEvent.click(agent);
    await userEvent.click(
      dialog.getByRole("checkbox", { name: /^Read repositories/ }),
    );
    await userEvent.click(save);
    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(sent("PATCH").map((c) => c.body)).toEqual([
      { agents: [AGENT_ID], permissions: ["message"] },
    ]);
  });

  it("shows the value of a new token one time", async () => {
    const { sent } = app([]);
    const { queryClient } = renderApp(PAGE);
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText");
    await user.click(await screen.findByRole("button", { name: "New token" }));
    const dialog = within(screen.getByRole("dialog"));
    const create = dialog.getByRole("button", { name: "Create token" });
    await user.type(dialog.getByLabelText("Name"), " Night job ");
    expect(create).toBeDisabled();
    await user.click(
      await dialog.findByRole("checkbox", { name: makeAgent().name }),
    );
    await user.selectOptions(dialog.getByLabelText("Ends"), "Never");
    await user.click(create);

    expect(await screen.findByText(TOKEN)).toBeVisible();
    expect(sent("POST").map((c) => c.body)).toEqual([
      {
        name: "Night job",
        agents: [AGENT_ID],
        permissions: ["message"],
        days: null,
      },
    ]);
    // Escape does not lose the value.
    await user.keyboard("{Escape}");
    expect(screen.getByText(TOKEN)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Copy: Token" }));
    expect(write).toHaveBeenCalledWith(TOKEN);
    expect(await screen.findByText("Copied.")).toBeVisible();

    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(screen.queryByText(TOKEN)).toBeNull();
    await waitFor(() => {
      const kept = queryClient
        .getMutationCache()
        .getAll()
        .map((m) => m.state.data);
      expect(JSON.stringify(kept)).not.toContain(TOKEN);
    });
    const queries = queryClient
      .getQueryCache()
      .getAll()
      .map((q) => q.state.data);
    expect(JSON.stringify(queries)).not.toContain(TOKEN);
  });

  it("does not close while the app makes the token", async () => {
    app([]);
    renderApp(PAGE);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "New token" }));
    const dialog = within(screen.getByRole("dialog"));
    await user.type(dialog.getByLabelText("Name"), "Job");
    await user.click(
      await dialog.findByRole("checkbox", { name: makeAgent().name }),
    );
    const answer = globalThis.fetch;
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    vi.stubGlobal("fetch", async (...args: Parameters<typeof fetch>) => {
      if (args[1]?.method === "POST") await gate;
      return answer(...args);
    });
    await user.click(dialog.getByRole("button", { name: "Create token" }));
    expect(dialog.getByRole("button", { name: "Cancel" })).toBeDisabled();
    await user.keyboard("{Escape}");
    expect(screen.getByRole("dialog")).toBeVisible();
    release();
    expect(await screen.findByText(TOKEN)).toBeVisible();
  });

  it("keeps the token selectable when the browser does not copy", async () => {
    app([]);
    renderApp(PAGE);
    const user = userEvent.setup();
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error());
    await user.click(
      await screen.findByRole("button", { name: "Copy: Login command" }),
    );
    expect(await screen.findByText(/did not copy it/)).toBeVisible();
  });
});

const proposal = (more: Partial<Proposal> = {}): Proposal => ({
  id: `prop-${"1".repeat(32)}`,
  program: "Claude Code",
  user_name: "Ann",
  agent_id: AGENT_ID,
  repository: "garden",
  branch: "fix/water",
  commit: "c".repeat(40),
  title: "Water later",
  state: "open",
  note: null,
  created_at: new Date(Date.now() - 5 * 60_000).toISOString(),
  updated_at: new Date().toISOString(),
  ...more,
});

describe("Settings > Connected programs > Proposed changes", () => {
  function proposed(first: Proposal[], programs = [program()]) {
    const state = { proposals: first };
    fakeApi((call) => {
      if (call.path === "/api/settings")
        return { status: 200, body: settingsBody({}) };
      if (call.path === "/api/programs")
        return { status: 200, body: { available: true, programs } };
      if (call.path === "/api/programs/proposals")
        return { status: 200, body: state };
      return undefined;
    });
    return state;
  }
  const rows = async () =>
    within(
      await screen.findByRole("list", { name: "Proposed changes" }),
    ).getAllByRole("listitem");

  it("shows the state of each one, and an event loads them again", async () => {
    // Also when the access of the program ended.
    const state = proposed(
      [
        proposal(),
        proposal({ id: "b", state: "merged", title: "Second" }),
        proposal({ id: "c", state: "declined", note: "The tests\nfail" }),
        proposal({ id: "d", state: "withdrawn", agent_id: GONE }),
      ],
      [],
    );
    renderApp(PAGE);
    const found = await rows();
    await waitFor(() => {
      expect(found[0]).toHaveTextContent(
        `Water laterOpenClaude Code → ${makeAgent().name} / garden5 min ago`,
      );
    });
    expect(found[1]).toHaveTextContent(/^SecondMerged/);
    expect(found[2]).toHaveTextContent(/Declined.*The tests fail/);
    expect(found[3]).toHaveTextContent(/Withdrawn.*→ No agent \/ garden/);
    const list = screen.getByRole("list", { name: "Proposed changes" });
    expect(within(list).queryByRole("button")).toBeNull();
    expect(within(list).queryByRole("link")).toBeNull();
    expect(list).not.toHaveTextContent("cccc");

    state.proposals = [proposal({ state: "merged" })];
    act(() => {
      FakeWebSocket.instances.at(-1)?.emit({
        topic: "programs",
        action: "updated",
        id: "programs",
      });
    });
    await waitFor(async () => {
      expect(await rows()).toHaveLength(1);
    });
    expect((await rows())[0]).toHaveTextContent("Merged");
  });

  it("shows each text as plain text", async () => {
    proposed([
      proposal({
        title: "<img src=x> \u202e[a](https://evil.example)",
        program: "Bot\u202e",
        state: "declined",
        note: "**no** \u200b<b>x</b>",
      }),
    ]);
    renderApp(PAGE);
    const [row] = await rows();
    expect(row).toHaveTextContent(
      "<img src=x> ⟨U+202E⟩[a](https://evil.example)",
    );
    expect(row).toHaveTextContent("Bot⟨U+202E⟩ →");
    expect(row).toHaveTextContent("**no** ⟨U+200B⟩<b>x</b>");
    expect(row?.querySelector("img, a, b")).toBeNull();
  });

  it("shows no card without a proposal", async () => {
    proposed([]);
    renderApp(PAGE);
    expect(await screen.findByText("Claude Code")).toBeVisible();
    expect(screen.queryByText("Proposed changes")).toBeNull();
  });
});

const message = (
  more: Partial<MachineMessageEntry> = {},
): MachineMessageEntry => ({
  type: "message",
  cursor: "c1",
  id: "inbox-1",
  role: "program",
  program: { program: "Claude Code", user_id: "u1", user_name: "Ann" },
  kind: "message",
  text: "**Is** the soil dry? /status",
  created_at: new Date().toISOString(),
  item_state: "queued",
  chips: [],
  failed: false,
  ...more,
});

describe("a message of a connected program", () => {
  const BASE = `/api/agents/${AGENT_ID}`;
  function chat(
    entries: MachineEntry[],
    items: unknown[] = [],
    ended: unknown[] = [],
  ) {
    const agent = makeAgent();
    fakeApi((call) => {
      if (call.method !== "GET") return undefined;
      const [path = "", query = ""] = call.path.split("?");
      const bodies: Record<string, unknown> = {
        [BASE]: {
          ...agent,
          definition: { ...agent.definition, kind: "machine" },
        },
        [`${BASE}/machine/chat`]: {
          agent_id: AGENT_ID,
          entries,
          next_cursor: null,
        },
        [`${BASE}/machine/inbox`]: {
          items: query.includes("state=waiting") ? items : ended,
          next_cursor: null,
        },
      };
      return path in bodies ? { status: 200, body: bodies[path] } : undefined;
    });
  }

  it("shows the program and the person, never You or the agent", async () => {
    chat([
      message({
        program: {
          program: "Bot\u202e, connected by Eve",
          user_id: "u1",
          user_name: "Ann",
        },
      }),
    ]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const list = await screen.findByRole("list", { name: "Chat history" });
    // The marks stay, and the /word is no link: this is no text of the agent.
    const text = await within(list).findByText("**Is** the soil dry? /status");
    const row = text.closest(".machine-program");
    expect(row).toHaveTextContent(
      "Program Bot⟨U+202E⟩, connected by Eveconnected by Ann:",
    );
    expect(row?.querySelector(".machine-program-by")).toHaveTextContent(
      /^connected by Ann$/,
    );
    expect(list).not.toHaveTextContent("You:");
    expect(list).not.toHaveTextContent("Agent:");
  });

  it("is a row of its own and counts for the activity", () => {
    expect(blocksOf([message()]).map((b) => b.type)).toEqual(["program"]);
    expect(activityOf([message()])).toBe("waiting");
    expect(activityOf([message({ item_state: "leased" })])).toBe("working");
    expect(activityOf([message({ item_state: "acked" })])).toBeNull();
  });

  it.each([
    ["quoted names", 'the program "Job]", connected by "Ann".'],
    ["plain names", "the program Job], connected by Ann."],
  ])("shows its sender and its own text in the inbox: %s", async (_, names) => {
    const item = (n: number, data: Record<string, unknown>) => ({
      id: `inbox-${String(n)}`,
      kind: "message",
      cause: "outside",
      cause_text: "Message from Job, connected by Ann",
      created_at: new Date().toISOString(),
      state: "queued",
      data,
      removable: true,
    });
    const note = `[This message comes from ${names} The program reads your answer.]\n\n`;
    chat(
      [],
      [
        item(2, {
          text: `${note}Water it.\n\n[a]\n\nEnd`,
          outside: { program: "Job]", user_id: "u1", user_name: "Ann" },
        }),
        // A record with no sender.
        item(1, { text: "Bare text" }),
      ],
      [
        {
          ...item(0, {
            text: `${note}Old text`,
            outside: { program: "Job]", user_id: "u1", user_name: "Ann" },
          }),
          state: "acked",
          removable: false,
        },
      ],
    );
    renderApp(`/agents/${AGENT_ID}/chat?view=inbox`);
    const list = await screen.findByRole("list", { name: "Waiting items" });
    const [first, second] = within(list).getAllByRole("listitem");
    expect(first).toHaveTextContent(/^ProgramJob\]\s*connected by Ann/);
    expect(first).toHaveTextContent("Water it. [a] End");
    expect(first).not.toHaveTextContent("This message comes from");
    const previous = await screen.findByRole("list", {
      name: "Previous items",
    });
    expect(previous).toHaveTextContent(
      /^Program · read · Job\]\s*connected by AnnOld text$/,
    );
    expect(second).toHaveTextContent("(no name)");
    expect(second).toHaveTextContent("Bare text");
    expect(list).not.toHaveTextContent("You");
  });

  it("is marked in the list of chats", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query.includes("max-width"),
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    }));
    fakeApi((call) =>
      call.path === "/api/chats"
        ? {
            status: 200,
            body: {
              chats: [
                {
                  agent_id: AGENT_ID,
                  unread: 0,
                  newest: {
                    role: "program",
                    text: "Is it dry?",
                    at: "2026-12-10T08:00:00+00:00",
                  },
                },
              ],
            },
          }
        : undefined,
    );
    renderApp("/agents");
    expect(await screen.findByText("Program: Is it dry?")).toBeVisible();
  });
});
