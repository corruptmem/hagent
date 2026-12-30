import { useQuery } from "@tanstack/react-query";
import { memo } from "react";
import {
  mentionsQuery,
  newerOf,
  type RoomMention,
  type RoomMessage,
} from "../../api/rooms";
import type { SessionState } from "../../api/session";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Markdown } from "../../components/Markdown";
import { nameText, visible } from "../../components/plainText";
import { Icon, StatusChip, type Tone } from "../../components/ui";
import { MENTION_REASONS, MENTION_STATES, ROOMS_TEXT } from "../../help";
import { chatTime, when } from "../inspect/format";
import { agentName, listOf } from "./names";
import { ReactButton, ReactionChips } from "./Reactions";
import { useReactions } from "./useReactions";

/** One message: who, when, the text, the reactions and the tagged agents. */
export const Message = memo(function Message({
  roomId,
  message,
  who,
  own,
  session,
}: {
  roomId: string;
  message: RoomMessage;
  who: string;
  own: boolean;
  session: SessionState | undefined;
}) {
  const { shown, toggle, button, busy, error } = useReactions(
    roomId,
    message,
    session,
  );
  const text = message.text ?? "";
  const withheld = message.withheld_from ?? [];
  return (
    <div className={own ? "traffic-message is-own" : "traffic-message"}>
      <div className="traffic-meta">
        <strong>{who}</strong>
        {/* An agent can have the name of a person, or of the app. */}
        {message.sender.kind === "agent" ? (
          <StatusChip title={ROOMS_TEXT.agentTitle}>
            {ROOMS_TEXT.agent}
          </StatusChip>
        ) : null}
        <time dateTime={message.at} title={when(message.at)}>
          {chatTime(message.at)}
        </time>
        {/* An app from before TASK-276 has no reactions. */}
        {message.reactions ? (
          <ReactButton
            who={who}
            shown={shown}
            toggle={toggle}
            button={button}
          />
        ) : null}
      </div>
      <div className="traffic-bubble">
        {message.sender.kind === "agent" ? (
          <Markdown text={text} />
        ) : (
          <p className="chat-user-text">{visible(text)}</p>
        )}
      </div>
      <ReactionChips shown={shown} toggle={toggle} busy={busy} />
      <ErrorMessage error={error} />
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
