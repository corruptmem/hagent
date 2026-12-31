/**
 * TASK-300: the card of a change of config files, and the card of a request for
 * the right to them.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type {
  ConfigFilesRequest,
  FileChangeRequest,
  FileContent,
  HarnessRequest,
} from "../../api/machineChat";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const BASE = `/api/agents/${AGENT_ID}/machine`;
const ID = `req-${"a".repeat(32)}`;
const DIGEST = "d".repeat(64);
const COMMON = {
  id: ID,
  state: "open",
  message_id: `post-${"b".repeat(32)}`,
  created_at: "2026-12-10T10:00:00+00:00",
  expires_at: "2026-12-17T10:00:00+00:00",
  decision: null,
  undos: [],
  entities: [],
  grant: null,
  grant_problem: null,
} as const;

const CONTENT: FileContent = {
  digest: DIGEST,
  files: [
    {
      path: "packages/heating.yaml",
      name: "packages/heating.yaml",
      diff: [
        { mark: "@", text: "12 equal lines", warnings: [] },
        { mark: "-", text: "  name: Heat", warnings: [] },
        { mark: "+", text: "  name: Heating", warnings: [] },
        { mark: "+", text: "  password: hunter2", warnings: ["secret"] },
      ],
    },
    {
      path: "scripts.yaml",
      name: "scripts.yaml",
      diff: [
        { mark: "+", text: "- action: shell_command.x", warnings: ["runs"] },
      ],
    },
  ],
};

function change(
  facts: Partial<FileChangeRequest["change"]> = {},
  changes: Partial<FileChangeRequest> = {},
): FileChangeRequest {
  return {
    ...COMMON,
    undos: [],
    entities: [],
    kind: "file_change",
    title: "Config file request: change 2 config files of Home Assistant",
    reason: "You asked for a frost guard.",
    change: {
      files: [
        {
          path: "packages/heating.yaml",
          action: "edit",
          base: "a",
          digest: "b",
          ha_writes: false,
        },
        {
          path: "scripts.yaml",
          action: "edit",
          base: "a",
          digest: "b",
          ha_writes: true,
        },
      ],
      digest: DIGEST,
      reload: ["input_boolean.reload", "script.reload"],
      restart: ["mqtt"],
      unused: [],
      unchecked: [],
      no_undo: null,
      active: null,
      problem: null,
      writing: false,
      operation: null,
      undoing: false,
      right_off: false,
      link_problem: null,
      ...facts,
    },
    ...changes,
  };
}

const approved = (facts: Partial<FileChangeRequest["change"]> = {}) =>
  change(
    { active: false, ...facts },
    { state: "approved", decision: DECISION },
  );

const DECISION = {
  by: "operator",
  at: "2026-12-10T11:00:00+00:00",
  note: null,
  version: null,
  granted: null,
  not_granted: null,
};

type Reply = { status: number; body: unknown };

function app(found: HarnessRequest, answer?: (c: Call) => Reply | undefined) {
  const agent = makeAgent();
  const { calls } = fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    const replied = answer?.(call);
    if (replied) return replied;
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
        body: {
          agent_id: AGENT_ID,
          next_cursor: null,
          entries: [{ type: "request", cursor: "c1", ...found, turn: null }],
        },
      };
    if (call.method === "GET" && path === `${BASE}/requests`)
      return {
        status: 200,
        body: { requests: found.state === "open" ? [found] : [] },
      };
    if (path === `${BASE}/requests/${ID}/content`)
      return { status: 200, body: CONTENT };
    if (call.method === "POST" && path.startsWith(`${BASE}/requests/`))
      return { status: 200, body: found };
    return undefined;
  });
  renderApp(`/agents/${AGENT_ID}/chat`);
  return calls;
}

async function card(name = "Approval request") {
  const view = within(
    await screen.findByRole("list", { name: "Chat history" }),
  );
  return within(await view.findByRole("region", { name }));
}

const posts = (calls: Call[]) => calls.filter((c) => c.method === "POST");

describe("a change of config files (TASK-300)", () => {
  it("shows the difference of each file, the reason and the warnings", async () => {
    const calls = app(change());
    const view = await card();
    expect(view.getByText(/You asked for a frost guard/)).toBeVisible();
    const first = await view.findByRole("region", {
      name: "Difference in packages/heating.yaml",
    });
    expect(first).toHaveTextContent("… 12 equal lines");
    expect(first).toHaveTextContent("- name: Heat");
    expect(first).toHaveTextContent("+ name: Heating");
    expect(first).toHaveTextContent("password: hunter2looks like a secret");
    expect(
      view.getByRole("region", { name: "Difference in scripts.yaml" }),
    ).toHaveTextContent("runs or sends");
    expect(view.getByText(/looks like a password, a key/)).toBeVisible();
    expect(view.getByText(/can start a program/)).toBeVisible();
    // Only scripts.yaml is a file that HA writes.
    expect(view.getAllByText(/writes this file itself/)).toHaveLength(1);
    const needs = view.getByRole("list", { name: "After the write" });
    expect(needs).toHaveTextContent("Needs a reload: input_boolean, script");
    expect(needs).toHaveTextContent("Needs a restart of Home Assistant: mqtt");
    expect(view.queryByRole("button", { name: /Reload|Restart/ })).toBeNull();
    await userEvent.type(view.getByLabelText("Note to the agent"), "Good");
    await userEvent.click(
      view.getByRole("button", { name: "Approve and write" }),
    );
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(1);
    });
    expect(posts(calls)[0]).toMatchObject({
      path: `${BASE}/requests/${ID}/approve`,
      body: { digest: DIGEST, note: "Good" },
    });
  });

  it("cannot approve another content or no content", async () => {
    app(change({ digest: "f".repeat(64) }));
    const view = await card();
    await view.findByRole("region", { name: "Difference in scripts.yaml" });
    expect(
      view.getByRole("button", { name: "Approve and write" }),
    ).toBeDisabled();
    expect(view.getByRole("button", { name: "Deny" })).toBeEnabled();
  });

  it("says where to turn the option of Home Assistant on", async () => {
    const problem =
      "the option for config files is off in Home Assistant. A person turns it on in Home Assistant: Settings > Devices & services > hagent > Configure";
    app(change({ link_problem: problem }));
    const view = await card();
    await view.findByRole("region", { name: "Difference in scripts.yaml" });
    expect(view.getByText(new RegExp("hagent > Configure"))).toBeVisible();
    expect(
      view.getByRole("button", { name: "Approve and write" }),
    ).toBeDisabled();
  });

  it("shows why an approval wrote nothing", async () => {
    app(
      change({
        problem: {
          code: "bad_request",
          message: "Invalid config for 'mqtt' at line 4",
          at: "2026-12-10T11:00:00+00:00",
          undo: false,
        },
      }),
    );
    const view = await card();
    const alert = view.getByRole("alert");
    expect(alert).toHaveTextContent("The last approval failed");
    expect(alert).toHaveTextContent("at line 4");
  });

  it("waits for the answer of Home Assistant", async () => {
    const calls = app(change({ writing: true, operation: "op1" }));
    const view = await card();
    expect(view.getByText(/waits for the answer/)).toBeVisible();
    expect(view.queryByRole("button", { name: /Approve/ })).toBeNull();
    await userEvent.click(view.getByRole("button", { name: "End the wait" }));
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(1);
    });
    expect(posts(calls)[0]).toMatchObject({
      path: `${BASE}/requests/${ID}/release`,
      body: { operation: "op1" },
    });
  });

  it("shows what is not active yet, and reloads", async () => {
    const calls = app(approved());
    const view = await card();
    expect(view.getByText(/Not active yet/)).toBeVisible();
    await userEvent.click(
      view.getByRole("button", { name: "Reload input_boolean, script" }),
    );
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(1);
    });
    expect(posts(calls)[0]).toMatchObject({
      path: `${BASE}/requests/${ID}/activate`,
      body: { action: "reload" },
    });
  });

  it("asks before a restart of Home Assistant", async () => {
    const calls = app(approved({ reload: [] }));
    const view = await card();
    expect(view.queryByRole("button", { name: /Reload/ })).toBeNull();
    const restart = view.getByRole("button", {
      name: "Restart Home Assistant…",
    });
    await userEvent.click(restart);
    // Inside the chat list, the message box would cover the buttons.
    expect(view.queryByRole("dialog")).toBeNull();
    const dialog = within(await screen.findByRole("dialog"));
    await userEvent.click(dialog.getByRole("button", { name: "Cancel" }));
    expect(posts(calls)).toHaveLength(0);
    await userEvent.click(restart);
    await userEvent.click(
      within(await screen.findByRole("dialog")).getByRole("button", {
        name: "Restart",
      }),
    );
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(1);
    });
    expect(posts(calls)[0]?.body).toEqual({ action: "restart", confirm: true });
    expect(await view.findByText(/restarts now/)).toBeVisible();
  });

  it("shows the action of a file with a hidden character in its name", async () => {
    const path = "packages/a\u00a0b.yaml";
    const name = "packages/a[U+00A0]b.yaml";
    app(
      change({
        files: [
          { path, action: "delete", base: "a", digest: null, ha_writes: false },
        ],
      }),
      (call) =>
        call.path.endsWith("/content")
          ? {
              status: 200,
              // An empty file has no lines, so only the action says what happens.
              body: { digest: DIGEST, files: [{ path, name, diff: [] }] },
            }
          : undefined,
    );
    const view = await card();
    const heading = await view.findByRole("heading", { name: /a\[U\+00A0\]b/ });
    expect(heading).toHaveTextContent(/delete/i);
  });

  it("says before the approval that a change has no undo, and why", async () => {
    app(change({ no_undo: "an undo would bring this problem back: x" }));
    const view = await card();
    expect(view.getByText("This change has no Undo:")).toBeVisible();
    expect(view.getByText(/bring this problem back: x/)).toBeVisible();
    expect(
      await view.findByRole("button", { name: "Approve and write" }),
    ).toBeEnabled();
  });

  it("offers no undo for such a change after the write", async () => {
    app(approved({ active: true, no_undo: "a reason" }));
    const view = await card();
    expect(view.getByText(/files are active/)).toBeVisible();
    expect(view.queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it("names what nobody checked, before and after the write", async () => {
    app(change({ unchecked: ["exampletest"] }));
    const view = await card();
    expect(view.getByText(/Not checked yet: exampletest/)).toHaveTextContent(
      "After your approval, a full check runs before the write",
    );
  });

  it("undoes the change", async () => {
    const calls = app(approved({ active: true, reload: [], restart: [] }));
    const view = await card();
    expect(view.getByText(/files are active/)).toBeVisible();
    await userEvent.click(view.getByRole("button", { name: "Undo" }));
    await waitFor(() => {
      expect(posts(calls)).toHaveLength(1);
    });
    expect(posts(calls)[0]).toMatchObject({
      path: `${BASE}/requests/${ID}/undo`,
      body: { decided_at: DECISION.at },
    });
  });
});

describe("a request for the right to the config files", () => {
  it("says what the right opens", async () => {
    const request: ConfigFilesRequest = {
      ...COMMON,
      undos: [],
      entities: [],
      kind: "config_files",
      title: "Config files access request: read the files and propose changes",
      reason: "To move the heating to a package.",
      config_files: true,
      grant: { base_version: 3, add: ["config_files"], changes: [] },
    };
    app(request);
    const view = await card();
    expect(view.getByText(/a person approves each one/)).toBeVisible();
    expect(view.getByRole("button", { name: "Approve" })).toBeEnabled();
    expect(view.queryByRole("button", { name: "Customise" })).toBeNull();
  });
});
