import { Link } from "@tanstack/react-router";
import type { ChatSummary, NewestMessage } from "../api/chats";
import type { Room } from "../api/rooms";
import type { AgentSummary } from "../api/types";
import { nameText } from "../components/plainText";
import { StatusChip } from "../components/ui";
import { UnreadBadge } from "../components/UnreadBadge";
import { findHarness, useHarnesses } from "../harnesses/descriptors";
import { CHATS_TEXT, PIN_TEXT, PROGRAM_TEXT, SUB_AGENTS } from "../help";
import { agentMode, initials } from "./agentMode";
import { plain } from "./chat/preview";
import { ago, when } from "./inspect/format";
import { RoomRow } from "./rooms/RoomRow";

function Preview({ newest }: { newest: NewestMessage | null }) {
  if (!newest) return CHATS_TEXT.none;
  return (
    <>
      {newest.role === "operator" ? `${CHATS_TEXT.sent} ` : null}
      {newest.role === "program" ? `${PROGRAM_TEXT.kind}: ` : null}
      {nameText(plain(newest.text))}
    </>
  );
}

/**
 * The agents and the rooms as a list of chats: the home screen of a phone
 * (TASK-267.3, TASK-268.3). Each row is one link to the chat, with the newest
 * message and the unread count. The chat with the newest message is first.
 */
export function ChatList({
  agents,
  chats,
  rooms,
  pins,
}: {
  agents: AgentSummary[];
  /** Undefined while the list loads or when it failed. */
  chats: ChatSummary[] | undefined;
  rooms: Room[];
  /** The open pins of each agent. */
  pins: Map<string, number>;
}) {
  const harnesses = useHarnesses();
  const byAgent = new Map((chats ?? []).map((c) => [c.agent_id, c]));
  const rows = [
    ...agents.map((agent) => ({
      agent,
      room: null,
      name: agent.name,
      at: byAgent.get(agent.id)?.newest?.at ?? "",
    })),
    // A new room has no message: its place comes from its start.
    ...rooms.map((room) => ({
      agent: null,
      room,
      name: room.name,
      at: room.newest?.at ?? room.created_at,
    })),
  ].sort(
    (a, b) =>
      (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0) ||
      a.name.localeCompare(b.name),
  );
  return (
    <ul className="chat-list" aria-label={CHATS_TEXT.list}>
      {rows.map(({ agent, room }) => {
        if (!agent) return <RoomRow key={room.id} room={room} />;
        const chat = byAgent.get(agent.id);
        const newest = chat?.newest ?? null;
        const unread = chat?.unread ?? 0;
        const waiting = pins.get(agent.id) ?? 0;
        const harness = findHarness(harnesses.data, agent.kind);
        const state =
          harness && !harness.available
            ? CHATS_TEXT.unavailable
            : agent.enabled
              ? null
              : CHATS_TEXT.off;
        return (
          <li key={agent.id}>
            <Link
              to="/agents/$agentId/chat"
              params={{ agentId: agent.id }}
              search={{}}
              className={unread > 0 ? "chat-link unread" : "chat-link"}
            >
              <span
                className={`agent-avatar large mode-${agentMode(agent)}`}
                aria-hidden="true"
              >
                {initials(agent.name)}
              </span>
              <span className="chat-link-main">
                <span className="chat-link-head">
                  <span className="chat-link-name">{agent.name}</span>
                  {newest ? (
                    <time dateTime={newest.at} title={when(newest.at)}>
                      {ago(newest.at)}
                    </time>
                  ) : null}
                </span>
                <span className="chat-link-line">
                  <span className="chat-link-text">
                    {chats ? <Preview newest={newest} /> : null}
                  </span>
                  <UnreadBadge count={unread} />
                </span>
                {state || waiting > 0 || agent.parent_agent_id ? (
                  <span className="chat-link-chips">
                    {agent.parent_agent_id ? (
                      <StatusChip tone="info">{SUB_AGENTS.mark}</StatusChip>
                    ) : null}
                    {state ? <StatusChip>{state}</StatusChip> : null}
                    {waiting > 0 ? (
                      <StatusChip tone="warning">
                        {PIN_TEXT.marker(waiting)}
                      </StatusChip>
                    ) : null}
                  </span>
                ) : null}
              </span>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}
