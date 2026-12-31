/**
 * TASK-210.36: the chat and the machine screen name the cause when no model
 * call of the agent works, and how many inbox items wait.
 */
import { screen, within } from "@testing-library/react";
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
  it("shows the memory kills, and the chat still works (TASK-301)", async () => {
    const message = "The kernel stopped 3 processes of this machine";
    const since = "2026-12-10T10:00:00+00:00";
    machineApp({
      problems: [{ code: "memory_kills", message, since, until: null }],
      waiting: 0,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const title = await screen.findByText("The machine used all of its memory");
    const box = within(title.parentElement as HTMLElement);
    expect(box.getByText(message)).toBeVisible();
    expect(box.getByText(/^Last time: /)).toBeVisible();
    expect(screen.queryByText("The agent cannot work")).toBeNull();
  });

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

  it("warns of a public repository with no waiting items (TASK-66.11)", async () => {
    const message = "The GitHub repository of climate-agent is public";
    machineApp({
      problems: [
        {
          code: "remote_public",
          message,
          since: "2026-12-10T10:00:00+00:00",
          until: null,
        },
      ],
      waiting: 3,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const title = await screen.findByText(
      "A repository of the agent is public",
    );
    const box = within(title.parentElement as HTMLElement);
    expect(box.getByText(message)).toBeVisible();
    expect(box.getByText(/^Seen as public: /)).toBeVisible();
    expect(box.queryByText(/inbox items wait/)).toBeNull();
  });

  it("keeps the chat open with a public repository and a restart", async () => {
    machineApp({
      problems: [
        {
          code: "remote_public",
          message: "The GitHub repository of climate-agent is public",
          since: null,
          until: null,
        },
        {
          code: "restart_needed",
          message: "hagent has a security update that needs a restart",
          since: null,
          until: null,
        },
      ],
      waiting: 0,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("The agent has warnings")).toBeVisible();
    expect(screen.getByText(/restart the machine in \/status/)).toBeVisible();
  });

  it("keeps a past failed call with a public repository", async () => {
    machineApp({
      problems: [
        {
          code: "model_call_refused",
          message: CAUSE,
          since: "2026-12-10T10:00:00+00:00",
          until: null,
        },
        {
          code: "remote_public",
          message: "The GitHub repository of climate-agent is public",
          since: "2026-12-11T10:00:00+00:00",
          until: null,
        },
      ],
      waiting: 0,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const title = await screen.findByText("The agent has warnings");
    const box = within(title.parentElement as HTMLElement);
    expect(box.getByText(/^Time: /)).toBeVisible();
    expect(box.getByText(/^Seen as public: /)).toBeVisible();
    expect(screen.queryByText("The agent cannot work")).toBeNull();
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

  it("asks for a restart that an update needs (TASK-259)", async () => {
    const message = "hagent has a security update that needs a restart";
    const restart = {
      code: "restart_needed",
      message,
      since: null,
      until: null,
    };
    machineApp({ problems: [restart], waiting: 0 });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const title = await screen.findByText(
      "Restart the machine to finish the update",
    );
    const box = within(title.parentElement as HTMLElement);
    expect(box.getByText(message)).toBeVisible();
    expect(
      box.getByText("Next step: restart the machine in /status."),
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

  it("shows the log of an agent that does not start (TASK-293.19)", async () => {
    const log = ["ImportError: no module <b>x</b>", "agentd: ended"];
    machineApp({
      problems: [
        {
          code: "agent_not_started",
          message: "The agent program ended 3 times.",
          since: null,
          until: null,
          inbox: "default",
          log,
        },
      ],
      waiting: 1,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const title = await screen.findByText("The agent does not start");
    const box = within(title.parentElement as HTMLElement);
    // The machine wrote the lines: they are text, never HTML.
    expect(box.getByLabelText("Log of the agent").textContent).toBe(
      log.join("\n"),
    );
    expect(box.getByText(/\/srv\/agent/)).toBeVisible();
    expect(box.getByText("No read since the app started")).toBeVisible();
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

  it("gives the steps to another model (TASK-247)", async () => {
    const message = "the provider anthropic is not set up";
    machineApp({
      problems: [
        { code: "model_not_callable", message, since: null, until: null },
      ],
      waiting: 1,
    });
    renderApp(`/agents/${AGENT_ID}/chat`);
    const title = await screen.findByText(
      "The default model of the agent is blocked",
    );
    const box = within(title.parentElement as HTMLElement);
    expect(box.getByText(message)).toBeVisible();
    const step = box.getByText(/^Next step: /).textContent;
    expect(step).toContain("/terminal");
    expect(step).toContain("AGENTD_MODEL in /srv/agent/settings.env");
    expect(step).toContain("systemctl restart agentd");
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
