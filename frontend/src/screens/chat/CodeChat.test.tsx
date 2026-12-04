/** A chat message of a code agent that waits for a turn (TASK-68). */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRouter,
} from "@tanstack/react-router";
import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";
import type { ChatMessage } from "../../api/types";
import { EntryView } from "./Entries";
import { OPEN, STATUS } from "./entryInfo";

const AGENT = "1".repeat(32);

function message(change: Partial<ChatMessage> = {}): ChatMessage {
  return {
    type: "turn",
    invocation_id: "9".repeat(32),
    source: "chat",
    text: "Fix the heating rule",
    created_at: "2026-01-01T00:00:00Z",
    finished_at: null,
    status: "pending",
    invocation_status: "running",
    path: null,
    fallback_reason: null,
    error: null,
    reply: null,
    turn_id: null,
    stop_reason: null,
    tool_calls: [],
    approvals: [],
    cost_usd: 0,
    peer: null,
    review: null,
    ...change,
  };
}

/** Render `node` in a query client and a router: a turn row has links. */
async function withClient(node: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  const router = createRouter({
    routeTree: createRootRoute({ component: () => node }),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  await screen.findByText("Fix the heating rule");
}

describe("pending chat message of a code agent", () => {
  it("shows the status and the reason of the wait", async () => {
    const reason = "another turn of the agent runs; the message waits";
    await withClient(
      <EntryView
        agentId={AGENT}
        entry={message({
          code_turn: { state: "pending", reason, turn_id: null },
        })}
      />,
    );
    expect(screen.getByText("Waiting for a turn")).toBeInTheDocument();
    expect(screen.getByText(reason)).toBeInTheDocument();
    expect(screen.getByText("Fix the heating rule")).toBeInTheDocument();
  });

  it("shows a default text without a reason", async () => {
    await withClient(<EntryView agentId={AGENT} entry={message()} />);
    expect(
      screen.getByText("The message waits for a turn."),
    ).toBeInTheDocument();
  });

  it("keeps polling a pending message", () => {
    expect(OPEN.has("pending")).toBe(true);
    expect(STATUS.pending[1]).toBe("warning");
  });
});

describe("operator turn while the agent budget is spent (TASK-142)", () => {
  it("shows the reason of the running turn", async () => {
    const reason =
      "the daily budget of the agent is spent; your message runs because a person sent it, and its cost still counts toward the budget";
    await withClient(
      <EntryView
        agentId={AGENT}
        entry={message({
          status: "running",
          code_turn: { state: "running", reason, turn_id: 4 },
        })}
      />,
    );
    expect(screen.getByText(reason)).toBeInTheDocument();
  });

  it("shows no reason for a running turn without one", async () => {
    await withClient(
      <EntryView
        agentId={AGENT}
        entry={message({
          status: "running",
          code_turn: { state: "running", reason: null, turn_id: 4 },
        })}
      />,
    );
    expect(screen.queryByText(/budget of the agent is spent/)).toBeNull();
  });
});
