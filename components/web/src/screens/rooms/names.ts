import type { RoomSender } from "../../api/rooms";
import type { SessionState } from "../../api/session";
import { nameText } from "../../components/plainText";
import { ROOMS_TEXT } from "../../help";

/** The name of an agent in one line of text. */
export const agentName = (name: string | null) =>
  name === null ? ROOMS_TEXT.deletedAgent : nameText(name, 80);

/** The name of the sender. A person has no name when the login was off. */
export function senderName(
  sender: RoomSender,
  session: SessionState | undefined,
): string {
  if (sender.name !== null) return nameText(sender.name, 80);
  if (sender.kind === "agent") return ROOMS_TEXT.deletedAgent;
  return session && !session.login ? ROOMS_TEXT.you : ROOMS_TEXT.aPerson;
}

const LIST = new Intl.ListFormat("en-GB", { type: "conjunction" });

/** A longer list of names says less than its count. */
export const MOST_NAMES = 4;

/** "Ada, Ben and Cid". */
export const listOf = (names: string[]) => LIST.format(names);
