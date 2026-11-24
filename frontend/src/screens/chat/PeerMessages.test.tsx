/**
 * Messages between peer agents in the chat timeline and the definition
 * form (task-55).
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { keys } from "../../api/queries";
import type {
  AgentDefinition,
  AgentSummary,
  ChatMessage,
} from "../../api/types";
import { PeersSection } from "../../components/PeersSection";
import { DEFAULTS } from "../../test/fakeApi";
import { EntryView } from "./Entries";
import { peerTitle, sentMessages } from "./peerInfo";

const SENDER = "1".repeat(32);
const RECEIVER = "2".repeat(32);
const CHILD = "3".repeat(32);
const GONE = "4".repeat(32);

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

function agent(id: string, name: string, parent: string | null = null) {
  const summary: AgentSummary = {
    id,
    name,
    enabled: true,
    version: 1,
    created_at: "2026-01-01T00:00:00Z",
    updated_at: "2026-01-01T00:00:00Z",
    private_store: null,
    parent_agent_id: parent,
  };
  return summary;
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

describe("the peers section of the definition form", () => {
  const agents = [
    agent(SENDER, "Occupancy"),
    agent(RECEIVER, "Heating"),
    agent(CHILD, "Helper", SENDER),
  ];

  it("offers live top-level agents by name, and flags a stale ID", async () => {
    const definition: AgentDefinition = {
      ...DEFAULTS,
      peers: { ...DEFAULTS.peers, send_to: [GONE] },
    };
    const onChange = vi.fn();
    withClient(
      <PeersSection
        definition={definition}
        agentId={SENDER}
        issues={[]}
        onChange={onChange}
      />,
      agents,
    );
    expect(
      screen.getByText(`${GONE} is not a live top-level agent. Remove it.`),
    ).toBeInTheDocument();
    const [sendTo] = screen.getAllByPlaceholderText("Search agents…");
    expect(sendTo).toBeDefined();
    if (!sendTo) return;
    await userEvent.type(sendTo, "e");
    // Heating only: not the agent itself, and not a sub-agent.
    const options = screen.getAllByRole("option").map((o) => o.textContent);
    expect(options.some((t) => t.includes("Heating"))).toBe(true);
    expect(options.some((t) => t.includes("Helper"))).toBe(false);
    expect(options.some((t) => t.includes("Occupancy"))).toBe(false);
  });
});
