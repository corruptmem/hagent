import type { RoomMember } from "../../api/rooms";
import { ROOMS_TEXT } from "../../help";
import { agentName } from "./names";

/** The entry of the list for each agent that is on. No agent has this ID. */
export const ALL = "all";

/** The members that the text names with "@name" (TASK-276.2). The longest name
 * wins. Two members with one name need a pick from the list. "@All" names each
 * agent that is on, unless an agent has this name. */
export function tagsIn(text: string, members: RoomMember[]): string[] {
  const own = members.map((m) => ({
    id: m.agent_id,
    name: agentName(m.name).toLowerCase(),
  }));
  const all = ROOMS_TEXT.all.toLowerCase();
  const names = (
    own.some((n) => n.name === all) ? own : [...own, { id: ALL, name: all }]
  ).sort((a, b) => b.name.length - a.name.length);
  const found = new Set<string>();
  for (const { index } of text.matchAll(/(?<![^\s(])@/g)) {
    const rest = text.slice(index + 1).toLowerCase();
    const hit = names.find(
      ({ name }) =>
        rest.startsWith(name) &&
        !/^[\p{L}\p{N}_]/u.test(rest.slice(name.length)),
    );
    if (hit?.id === ALL)
      for (const m of members) if (m.enabled) found.add(m.agent_id);
    if (
      hit &&
      hit.id !== ALL &&
      names.filter((n) => n.name === hit.name).length === 1
    )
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
