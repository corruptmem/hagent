// The connected programs (TASK-274).
import type { ProgramList, Proposal } from "../../src/api/programs";
import { AGENT_SUMMARIES } from "./agents";
import { DAY, HOUR, MINUTE, ago, hexId, sha } from "./util";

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

const proposal = (
  n: number,
  state: Proposal["state"],
  title: string,
  age: number,
  note: string | null = null,
): Proposal => ({
  id: `prop-${hexId(0xe002, n)}`,
  program:
    n === 4
      ? "a-nightly-job-with-a-long-name-and-no-space-that-must-wrap-on-a-phone-and-not-scroll-sideways"
      : "Claude Code",
  user_name: "Person A",
  agent_id: agentIds[n % 2] ?? "",
  repository: "garden",
  branch: `fix/${String(n)}`,
  commit: sha(n),
  title,
  state,
  note,
  created_at: ago(age),
  updated_at: ago(age),
});

export const proposalList = (): { proposals: Proposal[] } => ({
  proposals:
    fault() === "programs-off"
      ? []
      : [
          proposal(
            1,
            "open",
            "Water the beds an hour later in winter",
            5 * MINUTE,
          ),
          proposal(
            2,
            "merged",
            "Read the soil sensor before each run",
            3 * HOUR,
          ),
          proposal(
            3,
            "declined",
            "Remove the rain check",
            2 * DAY,
            "The rain check stops a run on a wet day. Keep it, and add a test for the new limit.",
          ),
          proposal(
            4,
            "withdrawn",
            "A_title_with_no_space_that_is_much_longer_than_the_width_of_a_phone_and_must_wrap",
            6 * DAY,
          ),
        ],
});
