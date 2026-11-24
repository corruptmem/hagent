/** Forks in the chat timeline (task-58). */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { ChatMessage } from "../../api/types";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { forkOrigin, forkTitle, shortTask, startedForks } from "./forkInfo";

const MAIN = "2".repeat(32);
const FORK = "3".repeat(32);

function message(change: Partial<ChatMessage> = {}): ChatMessage {
  return {
    type: "turn",
    invocation_id: MAIN,
    source: "schedule",
    text: "Check the rooms",
    created_at: "2026-01-01T00:00:00Z",
    finished_at: "2026-01-01T00:00:01Z",
    status: "ok",
    invocation_status: "ok",
    path: "agent_turn",
    fallback_reason: null,
    error: null,
    reply: "Done",
    turn_id: "8".repeat(32),
    stop_reason: null,
    tool_calls: [],
    approvals: [],
    cost_usd: 0.001,
    peer: null,
    fork: null,
    ...change,
  };
}

const fork = message({
  invocation_id: FORK,
  source: "fork",
  text: "Review the rules\nin detail",
  reply: "Nothing to change",
  fork: {
    task: "Review the rules\nin detail",
    origin: "tool",
    started_by: MAIN,
    handler: null,
  },
  tool_calls: [
    {
      seq: 1,
      tool: "self.get_pipeline",
      arguments: {},
      ok: true,
      error_code: null,
      result: "{}",
      result_cut: false,
    },
  ],
});

/** A fake app whose chat timeline holds `entries`. */
function timeline(entries: ChatMessage[]) {
  fakeApi((call) => {
    const path = call.path.split("?")[0];
    if (call.method === "GET" && path === `/api/agents/${AGENT_ID}`)
      return { status: 200, body: makeAgent() };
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

describe("forks in the timeline", () => {
  it("names the task and the origin of a fork", () => {
    expect(forkTitle(fork)).toBe("Review the rules");
    expect(forkTitle(message())).toBeNull();
    expect(forkOrigin(fork)).toBe("self.fork");
    expect(
      forkOrigin(
        message({
          source: "fork",
          fork: {
            task: "x",
            origin: "handler",
            started_by: MAIN,
            handler: { id: "h1", version: 2 },
          },
        }),
      ),
    ).toBe("handler h1");
  });

  it("shows a fork as its own closed thread that opens", async () => {
    timeline([{ ...fork, invocation_id: FORK }]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const title = await screen.findByText("Review the rules");
    expect(screen.getByText("Fork")).toBeInTheDocument();
    expect(screen.getByText("self.fork")).toBeInTheDocument();
    // Closed: the thread renders only when it opens.
    expect(screen.queryByRole("region", { name: "Fork thread" })).toBeNull();
    await userEvent.click(title);
    const thread = await screen.findByRole("region", { name: "Fork thread" });
    expect(within(thread).getByText("Nothing to change")).toBeInTheDocument();
    expect(within(thread).getByText("self.get_pipeline")).toBeInTheDocument();
    expect(within(thread).getByText("Started by")).toHaveAttribute(
      "href",
      expect.stringContaining(MAIN) as string,
    );
    expect(within(thread).getByText(/does not block/)).toBeInTheDocument();
  });

  it("lists the forks that a turn started below its row", async () => {
    const longTask = `Review the rules${" of the hall".repeat(40)}`;
    const main = message({
      tool_calls: [
        {
          seq: 1,
          tool: "self.fork",
          arguments: { task: longTask },
          ok: true,
          error_code: null,
          result: JSON.stringify({
            ok: true,
            data: { fork_id: FORK, status: "started" },
          }),
          result_cut: false,
        },
        {
          seq: 2,
          tool: "self.fork",
          arguments: { task: "Again" },
          ok: false,
          error_code: "fork_limit",
          result: "{}",
          result_cut: false,
        },
      ],
    });
    expect(startedForks(main.tool_calls).map((f) => f.forkId)).toEqual([
      FORK,
      null,
    ]);
    expect(shortTask("short")).toBe("short");
    expect(shortTask(longTask).length).toBeLessThanOrEqual(161);
    timeline([main]);
    renderApp(`/agents/${AGENT_ID}/chat`);
    const list = await screen.findByRole("list", { name: "Started forks" });
    const [first, second] = within(list).getAllByRole("listitem");
    if (!first || !second) throw new Error("two rows expected");
    expect(first).toHaveTextContent("Started a fork");
    // The task is cut to one short line; the title holds all of it.
    expect(first).not.toHaveTextContent(longTask);
    expect(within(first).getByTitle(longTask)).toBeInTheDocument();
    // The line links to the fork.
    expect(within(first).getByText("Open fork")).toHaveAttribute(
      "href",
      expect.stringContaining(FORK) as string,
    );
    expect(second).toHaveTextContent("No fork");
    expect(second).toHaveTextContent("fork_limit");
    expect(within(second).queryByText("Open fork")).toBeNull();
  });
});
