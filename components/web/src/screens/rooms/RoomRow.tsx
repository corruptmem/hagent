import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { Room } from "../../api/rooms";
import { sessionQuery } from "../../api/session";
import { nameText } from "../../components/plainText";
import { Icon, StatusChip } from "../../components/ui";
import { UnreadBadge } from "../../components/UnreadBadge";
import { ROOMS_TEXT } from "../../help";
import { plain } from "../chat/preview";
import { ago, when } from "../inspect/format";
import { agentName, senderName } from "./names";

/** A room in the list of the start screen: one link, with the newest message,
 * the unread count and the agents (TASK-268.3). */
export function RoomRow({ room }: { room: Room }) {
  const session = useQuery(sessionQuery()).data;
  const { newest, unread } = room;
  return (
    <li>
      <Link
        to="/rooms/$roomId"
        params={{ roomId: room.id }}
        className={unread > 0 ? "chat-link unread" : "chat-link"}
      >
        <span className="agent-avatar large room-avatar" aria-hidden="true">
          <Icon name="chat" size={18} />
        </span>
        <span className="chat-link-main">
          <span className="chat-link-head">
            <span className="chat-link-name">{nameText(room.name, 120)}</span>
            {newest ? (
              <time dateTime={newest.at} title={when(newest.at)}>
                {ago(newest.at)}
              </time>
            ) : null}
          </span>
          <span className="chat-link-line">
            <span className="chat-link-text">
              {newest
                ? `${senderName(newest.sender, session)}: ${nameText(plain(newest.text ?? ""))}`
                : ROOMS_TEXT.none}
            </span>
            <UnreadBadge count={unread} />
          </span>
          <span className="room-link-members">
            {room.paused ? (
              <StatusChip tone="warning">{ROOMS_TEXT.paused}</StatusChip>
            ) : room.quiet ? (
              <StatusChip>{ROOMS_TEXT.quiet}</StatusChip>
            ) : null}
            <span>
              {room.members.length > 0
                ? room.members.map((m) => agentName(m.name)).join(", ")
                : ROOMS_TEXT.empty}
            </span>
          </span>
        </span>
      </Link>
    </li>
  );
}
