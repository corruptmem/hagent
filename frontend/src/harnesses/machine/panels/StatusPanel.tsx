import { useQuery } from "@tanstack/react-query";
import { agentQuery } from "../../../api/queries";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { Loading } from "../../../components/ui";
import {
  DefinitionRows,
  OnOff,
} from "../../../screens/definition/DefinitionView";
import { useHarness } from "../../descriptors";
import { MachineProblems } from "../MachineProblems";
import type { PanelProps } from "./registry";

/** The on/off switch, the problems and the definition of the agent. */
export default function StatusPanel({ agentId }: PanelProps) {
  const agent = useQuery(agentQuery(agentId));
  const harness = useHarness(agent.data?.definition.kind);
  if (agent.error) return <ErrorMessage error={agent.error} />;
  if (!agent.data) return <Loading />;
  return (
    <div className="definition-view">
      <div className="definition-status">
        <OnOff agent={agent.data} />
        <span className="muted">Version {agent.data.version}</span>
      </div>
      <MachineProblems agentId={agentId} />
      <DefinitionRows agent={agent.data} harness={harness} />
    </div>
  );
}
