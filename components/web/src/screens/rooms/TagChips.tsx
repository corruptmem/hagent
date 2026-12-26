import type { RefObject } from "react";
import { hearsAll, type Room, type RoomMember } from "../../api/rooms";
import { Icon } from "../../components/ui";
import { ROOMS_TEXT } from "../../help";
import { agentName, listOf } from "./names";

/** What the person does not expect: a message with no tag reaches nobody. */
function warning(room: Room, tagged: boolean): string | null {
  if (room.paused) return ROOMS_TEXT.wakesPaused;
  if (room.members.length === 0) return ROOMS_TEXT.wakesNoMember;
  if (tagged || room.members.some(hearsAll)) return null;
  return room.members.some((m) => m.enabled)
    ? ROOMS_TEXT.wakesNone
    : ROOMS_TEXT.wakesOff;
}

/**
 * The agents that the next message tags, above the text (TASK-276.2). It takes
 * no place when there is no tag and nothing to warn of.
 */
export function TagChips({
  room,
  picked,
  onRemove,
  boxRef,
}: {
  room: Room;
  /** Only members that can get a tag now. */
  picked: RoomMember[];
  onRemove: (agentId: string) => void;
  boxRef: RefObject<HTMLTextAreaElement | null>;
}) {
  const names = picked.map((m) => agentName(m.name));
  const line = warning(room, picked.length > 0);
  return (
    <div className="room-tags">
      {picked.length > 0 ? (
        <div
          className="room-tag-chips"
          role="group"
          aria-label={ROOMS_TEXT.tagged}
        >
          {picked.map((m) => (
            <button
              key={m.agent_id}
              type="button"
              className="ghost room-tag"
              aria-label={ROOMS_TEXT.untag(agentName(m.name))}
              onClick={(e) => {
                onRemove(m.agent_id);
                // The chip goes. With a key, the focus needs a new place. After a
                // tap, the focus would open the keyboard of the phone.
                if (e.detail === 0) boxRef.current?.focus();
              }}
            >
              <span className="room-tag-chip">
                <span className="tag-name">{agentName(m.name)}</span>
                <Icon name="cross" size={12} />
              </span>
            </button>
          ))}
        </div>
      ) : null}
      <p className="visually-hidden" role="status">
        {names.length > 0 ? ROOMS_TEXT.tags(listOf(names)) : ""}
      </p>
      <p className="room-tag-line" role="status">
        {line}
      </p>
    </div>
  );
}
