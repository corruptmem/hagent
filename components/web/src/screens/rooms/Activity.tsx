import type { RoomMember } from "../../api/rooms";
import { ROOMS_TEXT } from "../../help";
import { agentName, listOf, MOST_NAMES } from "./names";

const some = (members: RoomMember[]) =>
  members.length > MOST_NAMES
    ? ROOMS_TEXT.countAgents(members.length)
    : listOf(members.map((m) => agentName(m.name)));

/** The agents that read the room now, and the ones that wait (TASK-276.2). */
export function Activity({ members }: { members: RoomMember[] }) {
  const reading = members.filter((m) => m.activity === "reading");
  const waiting = members.filter((m) => m.activity === "waiting");
  return (
    <p className="room-activity" role="status">
      {reading.length > 0 ? (
        <span className="room-reading">
          {ROOMS_TEXT.reading(some(reading), reading.length === 1)}
        </span>
      ) : null}
      {waiting.length > 0 ? (
        <span>{ROOMS_TEXT.waiting(some(waiting))}</span>
      ) : null}
    </p>
  );
}
