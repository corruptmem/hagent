/**
 * TASK-210.36: the chat and the machine screen name the cause when no model
 * call of the agent works, and how many inbox items wait.
 */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { MachineProblems } from "../../api/machineChat";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const BASE = `/api/agents/${AGENT_ID}/machine`;
const CAUSE =
  "The provider refused the call of openai/gpt-5.6-luna (HTTP 400): use /v1/responses";

function machineApp(found: Omit<MachineProblems, "last_read">) {
  const problems: MachineProblems = { last_read: null, ...found };
  const agent = makeAgent();
  const bodies: Record<string, unknown> = {
    [`/api/agents/${AGENT_ID}`]: {
      ...agent,
      definition: { ...agent.definition, kind: "machine" },
    },
    [`${BASE}/problems`]: problems,
    [`${BASE}/chat`]: { agent_id: AGENT_ID, entries: [], next_cursor: null },
    [`${BASE}/requests`]: { requests: [] },
    [`${BASE}/versions`]: {
      disk_used_bytes: 0,
      disk_cap_bytes: 0,
      disk_kept_bytes: 0,
      cap_full: false,
      broken_mounted: null,
      versions: [],
    },
  };
  return fakeApi((call) => {
    if (call.method === "POST" && call.path === `${BASE}/state`)
      return { status: 202, body: { action: "restart" } };
    const body = bodies[call.path.split("?")[0] ?? ""];
    return call.method === "GET" && body ? { status: 200, body } : undefined;
  });
}

describe("the problems of a machine agent (TASK-210.36)", () => {
  it.each(["chat", "code"])("shows the cause in the %s tab", async (tab) => {
    machineApp({
      problems: [
        {
          code: "model_call_refused",
          message: CAUSE,
          since: "2026-12-10T10:00:00+00:00",
          until: null,
        },
      ],
      waiting: 10,
    });
    renderApp(`/agents/${AGENT_ID}/${tab}`);
    const title = await screen.findByText("The agent cannot call its model");
    const box = title.parentElement as HTMLElement;
    expect(box).toHaveAttribute("role", "status");
    expect(within(box).getByText(CAUSE)).toBeVisible();
    expect(within(box).getByText(/^Last try: /)).toBeVisible();
    expect(within(box).getByText("10 inbox items wait.")).toBeVisible();
  });

  it("names the full disk and the next step (TASK-210.38)", async () => {
    const message = "The machine does not start. Next step: start the service";
    const disk = {
      code: "disk_start_failed",
      message,
      since: null,
      until: null,
    };
    machineApp({ problems: [disk], waiting: 1 });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const title = await screen.findByText("The disk of the machine is full");
    expect(
      within(title.parentElement as HTMLElement).getByText(message),
    ).toBeVisible();
  });

  it("names a limit that refused inbox items (TASK-266.1)", async () => {
    const message = "hagent refused new inbox items of a program";
    const since = "2026-12-24T10:00:00+00:00";
    machineApp({
      problems: [{ code: "inbox_limit", message, since, until: null }],
      waiting: 0,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const title = await screen.findByText(
      "hagent refused inbox items of the agent",
    );
    const box = within(title.parentElement as HTMLElement);
    expect(box.getByText(message)).toBeVisible();
    expect(box.getByText(/^Last try: /)).toBeVisible();
  });

  it.each([
    ["2026-12-10T10:00:00+00:00", /^Last read: /],
    [null, "No read since the app started"],
  ])("names an inbox that nobody reads (TASK-210.33)", async (since, line) => {
    const message = `The program can hang. ${"x".repeat(300)}`;
    machineApp({
      problems: [{ code: "inbox_not_read", message, since, until: null }],
      waiting: 2,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const title = await screen.findByText(
      "The agent does not read its messages",
    );
    const box = within(title.parentElement as HTMLElement);
    expect(box.getByText(message)).not.toHaveClass("machine-problem-cause");
    expect(box.getByText(line)).toBeVisible();
    expect(box.getByText("2 inbox items wait.")).toBeVisible();
  });

  const named = (code: string, inbox: string | null, message: string) => ({
    code,
    message,
    since: "2026-12-24T10:00:00+00:00",
    until: null,
    inbox,
  });

  it("names an inbox of a program that nobody reads (TASK-266.3)", async () => {
    const problem = named("inbox_not_read", "sensor", "Items wait in sensor.");
    machineApp({ problems: [problem], waiting: 2 });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const title = await screen.findByText("Nobody reads an inbox of the agent");
    const box = within(title.parentElement as HTMLElement);
    expect(box.getByText("Items wait in sensor.")).toBeVisible();
    expect(box.getByText(/^Next step: compare the name/)).toBeVisible();
    expect(box.getByText(/^Last read: /)).toBeVisible();
    // The two items are of `default`, which has no problem.
    expect(box.queryByText(/inbox items wait/)).toBeNull();
  });

  it("names an inbox where items build up (TASK-266.3)", async () => {
    const problem = named("inbox_behind", "default", "Items build up.");
    machineApp({ problems: [problem], waiting: 30 });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const title = await screen.findByText(
      "Items build up in an inbox of the agent",
    );
    const box = within(title.parentElement as HTMLElement);
    expect(box.getByText(/^Waiting since: /)).toBeVisible();
    expect(box.getByText(/^Next step: .*\/inbox/)).toBeVisible();
    expect(box.getByText("30 inbox items wait.")).toBeVisible();
  });

  it.each([
    ["inbox_limit", "The inboxes of the agent have problems"],
    ["budget_spent", "The agent cannot work"],
  ])("gives %s with a named inbox its own title", async (code, title) => {
    machineApp({
      problems: [
        named("inbox_not_read", "sensor", "a"),
        named("inbox_behind", "sensors", "b"),
        named(code, null, "c"),
      ],
      waiting: 0,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText(title)).toBeVisible();
  });

  it("shows the error of a failed setup and runs it again", async () => {
    const message =
      "The setup of the machine from its template failed: it ended with exit code 1.\nno such package\n<b>end</b>";
    const { calls } = machineApp({
      problems: [
        {
          code: "setup_failed",
          message,
          since: "2026-12-23T10:00:00+00:00",
          until: null,
        },
      ],
      waiting: 1,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const title = await screen.findByText("The setup of the machine failed");
    const box = within(title.parentElement as HTMLElement);
    expect(box.getByText(/it ended with exit code 1\.$/)).toBeVisible();
    // The output is text of the machine: no markup.
    expect(box.getByText(/no such package/).textContent).toBe(
      "no such package\n<b>end</b>",
    );
    await userEvent.click(
      box.getByRole("button", { name: "Run the setup again" }),
    );
    expect(calls).toContainEqual(
      expect.objectContaining({
        method: "POST",
        path: `${BASE}/state`,
        body: { action: "restart" },
      }),
    );
  });

  it("offers no new try while the setup runs", async () => {
    machineApp({
      problems: [
        {
          code: "setup_running",
          message: "The setup script of the template runs.",
          since: "2026-12-23T10:00:00+00:00",
          until: null,
        },
      ],
      waiting: 1,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findByText("The machine is being set up"),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: /setup again/ })).toBeNull();
  });

  it("gives a next step with the commands of the chat", async () => {
    const problem = { code: "inbox_not_read", message: "It can hang." };
    machineApp({
      problems: [{ ...problem, since: null, until: null }],
      waiting: 1,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const step = await screen.findByText(/^Next step: look at /);
    const text = step.textContent;
    expect(text).toContain("/logs");
    expect(text).toContain("/status");
    expect(text).toContain("/versions");
    expect(text.indexOf("logs")).toBeLessThan(text.indexOf("restart"));
  });

  it("has one title for two kinds of problems", async () => {
    const codes = ["inbox_not_read", "model_not_callable"];
    machineApp({
      problems: codes.map((code) => ({
        code,
        message: code,
        since: null,
        until: null,
      })),
      waiting: 1,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("The agent cannot work")).toBeVisible();
  });

  it("shows nothing when the model calls work", async () => {
    const { calls } = machineApp({ problems: [], waiting: 3 });
    renderApp(`/agents/${AGENT_ID}/chat`);
    await screen.findByText(/Write a message to start/);
    expect(calls.some((c) => c.path === `${BASE}/problems`)).toBe(true);
    expect(screen.queryByText(/cannot call its model/)).toBeNull();
  });

  it("names only the last call when no item waits", async () => {
    machineApp({
      problems: [
        {
          code: "model_call_refused",
          message: CAUSE,
          since: "2026-12-10T10:00:00+00:00",
          until: null,
        },
      ],
      waiting: 0,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("The last model call failed")).toBeVisible();
    expect(screen.getByText(/^Time: /)).toBeVisible();
    expect(screen.queryByText(/inbox items? wait/)).toBeNull();
  });
});
