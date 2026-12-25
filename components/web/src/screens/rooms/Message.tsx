import { useQuery } from "@tanstack/react-query";
import { memo } from "react";
import {
  mentionsQuery,
  newerOf,
  type RoomMention,
  type RoomMessage,
} from "../../api/rooms";
import { Markdown } from "../../components/Markdown";
import { nameText, visible } from "../../components/plainText";
import { Icon, StatusChip, type Tone } from "../../components/ui";
import { MENTION_REASONS, MENTION_STATES, ROOMS_TEXT } from "../../help";
import { chatTime, when } from "../inspect/format";
import { agentName, listOf } from "./names";

/** One message: who, when, the text, and the agents that it wakes. */
export const Message = memo(function Message({
  roomId,
  message,
  who,
  own,
}: {
  roomId: string;
  message: RoomMessage;
  who: string;
  own: boolean;
}) {
  const text = message.text ?? "";
  const withheld = message.withheld_from ?? [];
  return (
    <div className={own ? "traffic-message is-own" : "traffic-message"}>
      <p className="traffic-meta">
        <strong>{who}</strong>
        <time dateTime={message.at} title={when(message.at)}>
          {chatTime(message.at)}
        </time>
      </p>
      <div className="traffic-bubble">
        {message.sender.kind === "agent" ? (
          <Markdown text={text} />
        ) : (
          <p className="chat-user-text">{visible(text)}</p>
        )}
      </div>
      {message.mentions.length > 0 ? (
        <Mentions roomId={roomId} message={message} />
      ) : null}
      {withheld.length > 0 ? (
        <p className="room-withheld">
          <Icon name="lock" size={14} />
          <span>
            {ROOMS_TEXT.withheld(
              listOf(withheld.map((a) => agentName(a.name))),
              who,
            )}
          </span>
        </p>
      ) : null}
    </div>
  );
});

const TONES: Record<RoomMention["state"], Tone> = {
  waiting: "info",
  done: "success",
  refused: "warning",
  failed: "error",
};

function Mentions({
  roomId,
  message,
}: {
  roomId: string;
  message: RoomMessage;
}) {
  // The history can be older than the state of a mention that waited.
  const newer = useQuery(mentionsQuery(roomId, message)).data;
  const waited = message.mentions.some((m) => m.state === "waiting");
  const { mentions } = waited ? newerOf(newer, message) : message;
  return (
    <ul className="room-mentions" aria-label={ROOMS_TEXT.mentions}>
      {mentions.map((m) => (
        <li key={m.agent_id}>
          <StatusChip tone={TONES[m.state]}>
            {`${agentName(m.name)}: ${MENTION_STATES[m.state]}`}
          </StatusChip>
          {m.code ? (
            <span className="meta">
              {MENTION_REASONS[m.code] ?? nameText(m.code, 60)}
            </span>
          ) : null}
        </li>
      ))}
    </ul>
  );
}
