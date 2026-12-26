// The connected programs (TASK-274).
import type { ProgramList } from "../../src/api/programs";
import { AGENT_SUMMARIES } from "./agents";
import { DAY, HOUR, ago, hexId } from "./util";

const agentIds = AGENT_SUMMARIES.map((a) => a.id);
const fault = () => new URLSearchParams(location.search).get("fault");

export const programList = (): ProgramList =>
  fault() === "programs-off"
    ? { available: false, programs: [] }
    : {
        available: true,
        programs: [
          {
            id: hexId(0xe001, 1),
            kind: "oauth",
            name: "Claude Code",
            client_id: "https://program.example/client.json",
            user_id: "p1",
            user_name: "Person A",
            agents: agentIds.slice(0, 2),
            permissions: ["message", "read", "propose"],
            created_at: ago(9 * DAY),
            expires_at: ago(-171 * DAY),
            used_at: ago(2 * HOUR),
          },
          {
            id: hexId(0xe001, 2),
            kind: "token",
            name: "a-nightly-job-with-a-long-name-and-no-space-that-must-wrap-on-a-phone-and-not-scroll-sideways",
            client_id: null,
            user_id: "p2",
            user_name: "Person B",
            agents: [...agentIds, hexId(0xdead, 1)],
            permissions: ["message"],
            created_at: ago(DAY),
            expires_at: null,
            used_at: null,
          },
        ],
      };
