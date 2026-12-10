import { useQuery } from "@tanstack/react-query";
import { agentQuery } from "../../../api/queries";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { Loading } from "../../../components/ui";
import { OperatorInstructions } from "../../../screens/definition/DefinitionView";
import type { PanelProps } from "./registry";

/** The operator instructions of the agent. */
export default function BriefPanel({ agentId }: PanelProps) {
  const agent = useQuery(agentQuery(agentId));
  if (agent.error) return <ErrorMessage error={agent.error} />;
  if (!agent.data) return <Loading />;
  return (
    <div className="definition-view">
      <OperatorInstructions
        agent={agent.data}
        onReload={async () => {
          await agent.refetch();
        }}
      />
    </div>
  );
}
