import { useQuery } from "@tanstack/react-query";
import { proposalsQuery, type Proposal } from "../../../api/programs";
import { agentsQuery } from "../../../api/queries";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { StatusChip } from "../../../components/ui";
import { PROGRAMS } from "../../../help";
import { ago, when } from "../../inspect/format";
import { SettingCard } from "../parts";

const TONES = {
  open: "info",
  merged: "success",
  declined: "warning",
  withdrawn: "neutral",
} as const;

/** The changes that the programs proposed (TASK-274.4). The agent decides, so this
 * card has no control. It shows only when there is a proposal. */
export function Proposals() {
  const list = useQuery(proposalsQuery());
  const agents = useQuery(agentsQuery());
  const proposals = list.data?.proposals ?? [];
  if (proposals.length === 0 && !list.error) return null;
  const agentName = (id: string) => {
    const found = agents.data?.find((a) => a.id === id);
    return found
      ? nameText(found.name, 80)
      : agents.data
        ? PROGRAMS.noAgentLeft
        : "…";
  };
  return (
    <SettingCard title={PROGRAMS.proposals}>
      <ErrorMessage error={list.error} />
      <ul className="program-list" aria-label={PROGRAMS.proposals}>
        {proposals.map((p) => (
          <ProposalRow key={p.id} proposal={p} agent={agentName(p.agent_id)} />
        ))}
      </ul>
    </SettingCard>
  );
}

function ProposalRow({
  proposal,
  agent,
}: {
  proposal: Proposal;
  agent: string;
}) {
  const { state, note } = proposal;
  return (
    <li>
      <div className="program-main">
        <div className="program-head">
          <bdi className="account-name">
            {proposal.title ? nameText(proposal.title) : PROGRAMS.noTitle}
          </bdi>
          <StatusChip tone={TONES[state]}>{PROGRAMS.states[state]}</StatusChip>
        </div>
        {/* Each name is apart, so that none can turn the line. */}
        <span className="proposal-way">
          <bdi>{nameText(proposal.program, 100)}</bdi>
          {" → "}
          <bdi>{agent}</bdi>
          {" / "}
          <bdi>{nameText(proposal.repository, 80)}</bdi>
        </span>
        {state === "declined" && note ? (
          <p className="proposal-note">
            <bdi>{nameText(note, 2000)}</bdi>
          </p>
        ) : null}
        <time
          className="meta"
          dateTime={proposal.created_at}
          title={when(proposal.created_at)}
        >
          {ago(proposal.created_at)}
        </time>
      </div>
    </li>
  );
}
