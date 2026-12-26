// The list of chats (TASK-267.3): the newest message and the unread count.
import type { ChatSummary, NewestMessage } from "../../src/api/chats";
import { AGENT_SUMMARIES } from "./agents";
import { DAY, HOUR, MINUTE, ago } from "./util";

const ROWS: [number, NewestMessage | null][] = [
  [
    2,
    {
      role: "agent",
      text: "**The hall is warm again.** The valve was closed since 07:10.",
      at: ago(4 * MINUTE),
    },
  ],
  [
    0,
    {
      role: "operator",
      text: "Look at the hot water again tomorrow.",
      at: ago(3 * HOUR),
    },
  ],
  [
    100,
    { role: "agent", text: "The report of the night is ready.", at: ago(DAY) },
  ],
  [0, null],
  [
    1,
    {
      role: "app",
      text: "Access to switch.example_pump",
      at: ago(40 * MINUTE),
    },
  ],
  [
    0,
    {
      role: "program",
      text: "The branch with the new valve table is ready.",
      at: ago(6 * DAY),
    },
  ],
];

export const chatSummaries = (): ChatSummary[] =>
  AGENT_SUMMARIES.map((agent, i) => {
    const [unread, newest] = ROWS[i % ROWS.length] ?? [0, null];
    return { agent_id: agent.id, unread, newest };
  });
