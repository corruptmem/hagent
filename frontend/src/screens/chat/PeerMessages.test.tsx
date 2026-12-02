/**
 * Messages between peer agents in the chat timeline (task-55).
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";
import { keys } from "../../api/queries";
import type { AgentSummary, ChatMessage } from "../../api/types";
import { EntryView } from "./Entries";
import { peerTitle, sentMessages } from "./peerInfo";

const SENDER = "1".repeat(32);
const RECEIVER = "2".repeat(32);

function message(change: Partial<ChatMessage> = {}): ChatMessage {
  return {
    type: "turn",
    invocation_id: "9".repeat(32),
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
    ...change,
  };
}

function withClient(node: ReactNode, agents: AgentSummary[] = []) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  client.setQueryData(keys.agents, agents);
  return render(
    <QueryClientProvider client={client}>{node}</QueryClientProvider>,
  );
}

describe("peer messages in the timeline", () => {
  it("names the sender of a received message", () => {
    const received = message({
      source: "peer",
      text: "Room 2 is empty.\nMore",
      peer: { agent_id: SENDER, agent_name: "Occupancy", depth: 1 },
    });
    expect(peerTitle(received)).toBe("From Occupancy: Room 2 is empty.");
    expect(peerTitle(message())).toBeNull();
    withClient(<EntryView agentId={RECEIVER} entry={received} />);
    expect(
      screen.getByText("From Occupancy: Room 2 is empty."),
    ).toBeInTheDocument();
    // The source shows as a word (task-56).
    expect(screen.getByText("Peer")).toBeInTheDocument();
  });

  it("shows each sent message below the row, also a refused one", () => {
    const sent = message({
      tool_calls: [
        {
          seq: 1,
          tool: "peer.send",
          arguments: { to: RECEIVER, text: "Is room 2 empty?" },
          ok: true,
          error_code: null,
          result: JSON.stringify({
            ok: true,
            data: {
              invocation_id: "7".repeat(32),
              to: { id: RECEIVER, name: "Heating" },
              depth: 1,
              status: "queued",
            },
          }),
          result_cut: false,
        },
        {
          seq: 2,
          tool: "peer.send",
          arguments: { to: "Heating", text: "Again?" },
          ok: false,
          error_code: "peer_rate_limit",
          result: "{}",
          result_cut: false,
        },
        {
          seq: 3,
          tool: "ha.get_state",
          arguments: {},
          ok: true,
          error_code: null,
          result: "{}",
          result_cut: false,
        },
      ],
    });
    expect(sentMessages(sent.tool_calls).map((m) => m.to)).toEqual([
      "Heating",
      "Heating",
    ]);
    withClient(<EntryView agentId={SENDER} entry={sent} />);
    const list = screen.getByRole("list", { name: "Messages to peer agents" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("To Heating");
    expect(rows[0]).toHaveTextContent("Is room 2 empty?");
    expect(rows[1]).toHaveTextContent("Not sent to Heating");
    expect(rows[1]).toHaveTextContent("peer_rate_limit");
  });
});
