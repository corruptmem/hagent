import type { RoomMember } from "../../api/rooms";
import { agentName } from "./names";

/** The members that the text names with "@name" (TASK-276.2). The longest name
 * wins. Two members with one name need a pick from the list. */
export function tagsIn(text: string, members: RoomMember[]): string[] {
  const names = members
    .map((m) => ({ id: m.agent_id, name: agentName(m.name).toLowerCase() }))
    .sort((a, b) => b.name.length - a.name.length);
  const found = new Set<string>();
  for (const { index } of text.matchAll(/(?<![^\s(])@/g)) {
    const rest = text.slice(index + 1).toLowerCase();
    const hit = names.find(
      ({ name }) =>
        rest.startsWith(name) &&
        !/^[\p{L}\p{N}_]/u.test(rest.slice(name.length)),
    );
    if (hit && names.filter((n) => n.name === hit.name).length === 1)
      found.add(hit.id);
  }
  return [...found];
}

/** The picks after an edit of the text: a new "@name" tags the agent, and a
 * deleted one takes the tag away. A pick of a chip stays. */
export function picksAfter(
  picks: string[],
  before: string,
  after: string,
  members: RoomMember[],
): string[] {
  const old = tagsIn(before, members);
  const now = tagsIn(after, members);
  const kept = picks.filter((id) => !old.includes(id) || now.includes(id));
  return [
    ...kept,
    ...now.filter((id) => !old.includes(id) && !kept.includes(id)),
  ];
}
