import { CHATS_TEXT } from "../help";

/** The number of unread messages of a chat (TASK-267.3). */
export function UnreadBadge({ count }: { count: number }) {
  if (count <= 0) return null;
  return (
    <span className="unread-badge num">
      <span aria-hidden="true">{count >= 100 ? "99+" : count}</span>
      <span className="visually-hidden">{CHATS_TEXT.unread(count)}</span>
    </span>
  );
}
