import { hearsAll, type RoomMember } from "../../api/rooms";
import { ROOMS_TEXT } from "../../help";
import { agentName, listOf, MOST_NAMES } from "./names";

/** Who gets a message with no tag. */
function readers(members: RoomMember[]): string {
  const on = members.filter((m) => m.enabled);
  const hear = on.filter(hearsAll);
  if (hear.length === 0) return ROOMS_TEXT.wakesNone;
  if (hear.length === on.length) return ROOMS_TEXT.readsAll;
  return hear.length > MOST_NAMES
    ? ROOMS_TEXT.readsMany(hear.length)
    : ROOMS_TEXT.reads(
        listOf(hear.map((m) => agentName(m.name))),
        hear.length === 1,
      );
}

/**
 * The agents that the next message tags (TASK-268.3). A sentence names them
 * before the person sends. With no tag, it names the agents that read each
 * message (TASK-276.2).
 */
export function WakePicker({
  members,
  paused,
  picked,
  onPick,
}: {
  members: RoomMember[];
  paused: boolean;
  /** Only members that can wake now. */
  picked: RoomMember[];
  onPick: (agentIds: string[]) => void;
}) {
  const ids = picked.map((m) => m.agent_id);
  const ready = members.filter((m) => m.enabled).map((m) => m.agent_id);
  const all = ready.length > 0 && ids.length === ready.length;
  return (
    <div className="room-wake">
      {members.length > 0 && !paused ? (
        <div
          className="filter-chips room-wake-agents"
          role="group"
          aria-label={ROOMS_TEXT.wakeGroup}
        >
          {ready.length > 1 ? (
            <button
              type="button"
              className="filter-chip"
              aria-pressed={all}
              onClick={() => {
                onPick(all ? [] : ready);
              }}
            >
              {ROOMS_TEXT.all}
            </button>
          ) : null}
          {members.map((m) => {
            const on = ids.includes(m.agent_id);
            return (
              <button
                key={m.agent_id}
                type="button"
                className="filter-chip"
                aria-pressed={on}
                disabled={!m.enabled}
                onClick={() => {
                  onPick(
                    on
                      ? ids.filter((id) => id !== m.agent_id)
                      : [...ids, m.agent_id],
                  );
                }}
              >
                {agentName(m.name)}
                {m.enabled ? null : ` (${ROOMS_TEXT.off})`}
              </button>
            );
          })}
        </div>
      ) : null}
      <p className="room-wake-line" role="status">
        {paused
          ? ROOMS_TEXT.wakesPaused
          : members.length === 0
            ? ROOMS_TEXT.wakesNoMember
            : picked.length === 0
              ? readers(members)
              : all && ids.length > MOST_NAMES
                ? ROOMS_TEXT.tagsAll(ids.length)
                : ROOMS_TEXT.tags(listOf(picked.map((m) => agentName(m.name))))}
      </p>
    </div>
  );
}
