/**
 * TASK-210.5: the AG-UI runs of a machine agent in the chat.
 *
 * The chat asks the harness registry for the run view: a machine agent
 * shows its runs (text, tool groups, views, errors), an agent of another
 * harness shows the plain reply. A run that the agent started shows as a
 * message of the agent.
 */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type {
  AgentKind,
  AguiRun,
  ChatAgentRun,
  ChatEntry,
  ChatMessage,
} from "../../api/types";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { blocks, groupLine, viewUri } from "./runItems";

const INV = "2".repeat(32);

function run(change: Partial<AguiRun> = {}): AguiRun {
  return {
    run_id: "run-1",
    thread_id: `hagent-chat-${AGENT_ID}`,
    invocation_id: INV,
    source: "chat",
    status: "finished",
    started_at: "2026-01-01T00:00:00Z",
    finished_at: "2026-01-01T00:00:02Z",
    error: null,
    event_count: 9,
    bytes: 900,
    items: [
      { kind: "step", name: "plan", status: "started" },
      {
        kind: "text",
        message_id: "u1",
        role: "user",
        text: "Show the chart",
      },
      {
        kind: "tool",
        tool_call_id: "c1",
        name: "read_history",
        args: '{"hours": 24}',
        result: '{"points": 3}',
        done: true,
      },
      {
        kind: "tool",
        tool_call_id: "c2",
        name: "draw_chart",
        args: "{}",
        result: null,
        done: false,
      },
      {
        kind: "activity",
        message_id: "a1",
        activity_type: "mcp-apps",
        content: { resourceUri: "ui://agent/chart" },
      },
      { kind: "state", snapshot: { secret_state: 1 } },
      { kind: "custom", name: "hagent.result", value: { ok: true } },
      {
        kind: "text",
        message_id: "m1",
        role: "assistant",
        text: "The chart is **ready**.",
      },
    ],
    ...change,
  };
}

function turn(change: Partial<ChatMessage> = {}): ChatMessage {
  return {
    type: "turn",
    invocation_id: INV,
    source: "chat",
    text: "Show the chart",
    created_at: "2026-01-01T00:00:00Z",
    finished_at: "2026-01-01T00:00:02Z",
    status: "ok",
    invocation_status: "ok",
    path: "machine",
    fallback_reason: null,
    error: null,
    reply: "The plain reply",
    turn_id: null,
    stop_reason: null,
    tool_calls: [],
    cost_usd: 0.002,
    runs: [run()],
    ...change,
  };
}

const agentRun: ChatAgentRun = {
  ...run({
    run_id: "run-agent",
    invocation_id: null,
    source: "agent",
    started_at: "2026-01-01T00:05:00Z",
    items: [
      {
        kind: "text",
        message_id: "m9",
        role: "assistant",
        text: "The tank is full.",
      },
    ],
  }),
  type: "run",
  created_at: "2026-01-01T00:05:00Z",
};

/** A fake app with an agent of `kind` whose timeline holds `entries`. */
function timeline(kind: AgentKind, entries: ChatEntry[]) {
  const agent = makeAgent();
  fakeApi((call) => {
    const path = call.path.split("?")[0];
    if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
      return {
        status: 200,
        body: { ...agent, definition: { ...agent.definition, kind } },
      };
    if (
      call.method === "GET" &&
      path === `/api/agents/${AGENT_ID}/chat/timeline`
    )
      return {
        status: 200,
        body: {
          agent_id: AGENT_ID,
          agent_enabled: true,
          next_cursor: null,
          entries,
        },
      };
    return undefined;
  });
}

describe("the run view of the machine harness (TASK-210.5)", () => {
  it("groups the tool calls and drops the run plumbing", () => {
    const parts = blocks(run().items);
    expect(
      parts.map((b) => (b.kind === "tools" ? "tools" : b.item.kind)),
    ).toEqual(["tools", "activity", "text"]);
    const tools = parts[0];
    expect(tools?.kind === "tools" ? tools.tools.length : 0).toBe(2);
  });

  it("names a tool group and reads the URI of a view", () => {
    expect(
      groupLine([
        {
          kind: "tool",
          tool_call_id: "c",
          name: "x",
          args: "",
          result: null,
          done: true,
        },
      ]),
    ).toMatch(/^Used 1 /);
    expect(viewUri({ resourceUri: "ui://a/b" })).toBe("ui://a/b");
    expect(viewUri({ resourceUri: 3 })).toBeNull();
    expect(viewUri(null)).toBeNull();
  });

  it("shows the runs of a machine agent in the chat", async () => {
    timeline("machine", [agentRun, turn()]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const reply = await screen.findByText("ready");
    expect(reply.tagName).toBe("STRONG");
    // The run view replaces the plain reply.
    expect(screen.queryByText("The plain reply")).toBeNull();
    // The view of an MCP App, the tool group, no state and no custom value.
    expect(screen.getByRole("note")).toHaveTextContent("ui://agent/chart");
    expect(screen.queryByText(/secret_state/)).toBeNull();
    const group = screen.getByText(/^Used 2 /);
    await userEvent.click(group);
    const list = screen.getByRole("list", { name: "Tool calls" });
    expect(within(list).getByText("Read history")).toBeInTheDocument();
    expect(within(list).getByText("running")).toBeInTheDocument();
    // The run that the agent started.
    expect(screen.getByText("Started by the agent")).toBeInTheDocument();
    expect(screen.getByText("The tank is full.")).toBeInTheDocument();
  });

  it("shows the error of a failed run", async () => {
    timeline("machine", [
      turn({
        status: "failed",
        invocation_status: "error",
        runs: [
          run({
            status: "error",
            error: "the agent ended the run with an error",
            items: [
              {
                kind: "error",
                message: "The device did not answer.",
                code: "device_timeout",
              },
            ],
          }),
        ],
      }),
    ]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findByText("The device did not answer."),
    ).toBeInTheDocument();
    expect(screen.getByText("device_timeout")).toBeInTheDocument();
  });

  it("shows the plain reply for a harness without a run view", async () => {
    timeline("pipeline", [turn()]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(await screen.findByText("The plain reply")).toBeInTheDocument();
    expect(screen.queryByRole("note")).toBeNull();
  });
});
