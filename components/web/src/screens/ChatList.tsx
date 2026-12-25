import { Link } from "@tanstack/react-router";
import type { ChatSummary, NewestMessage } from "../api/chats";
import type { AgentSummary } from "../api/types";
import { nameText } from "../components/plainText";
import { StatusChip } from "../components/ui";
import { UnreadBadge } from "../components/UnreadBadge";
import { findHarness, useHarnesses } from "../harnesses/descriptors";
import { CHATS_TEXT, PIN_TEXT, SUB_AGENTS } from "../help";
import { agentMode, initials } from "./agentMode";
import { ago, when } from "./inspect/format";

/** The text without the marks of Markdown that a line of text shows most. */
function plain(text: string): string {
  return text
    .replace(/^#{1,6} /, "")
    .replace(/\*\*|`/g, "")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1");
}

function Preview({ newest }: { newest: NewestMessage | null }) {
  if (!newest) return CHATS_TEXT.none;
  return (
    <>
      {newest.role === "operator" ? `${CHATS_TEXT.sent} ` : null}
      {nameText(plain(newest.text))}
    </>
  );
}

/**
 * The agents as a list of chats: the home screen of a phone (TASK-267.3). Each
 * row is one link to the chat, with the newest message and the unread count.
 * The chat with the newest message is first.
 */
export function ChatList({
  agents,
  chats,
  pins,
}: {
  agents: AgentSummary[];
  /** Undefined while the list loads or when it failed. */
  chats: ChatSummary[] | undefined;
  /** The open pins of each agent. */
  pins: Map<string, number>;
}) {
  const harnesses = useHarnesses();
  const byAgent = new Map((chats ?? []).map((c) => [c.agent_id, c]));
  const time = (a: AgentSummary) =>
    Date.parse(byAgent.get(a.id)?.newest?.at ?? "") || 0;
  const rows = [...agents].sort(
    (a, b) => time(b) - time(a) || a.name.localeCompare(b.name),
  );
  return (
    <ul className="chat-list" aria-label={CHATS_TEXT.list}>
      {rows.map((agent) => {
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
