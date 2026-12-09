import {
  hasCommand,
  useHarness,
  useHarnesses,
} from "../../harnesses/descriptors";
import { useQuery } from "@tanstack/react-query";
import { Navigate } from "@tanstack/react-router";
import { agentQuery } from "../../api/queries";
import { Intro } from "../../components/helpText";
import { Loading } from "../../components/ui";
import { GoalPanel } from "./Goal";

/**
 * The goal view of a code agent (TASK-145): the goal, its done criteria,
 * its status and the last verdict. Only a code agent has a
 * goal. For another agent, the tab opens the definition. It waits for the
 * agent kind, so that such an agent sends no goal request.
 */
export function GoalTab({ agentId }: { agentId: string }) {
  const agent = useQuery(agentQuery(agentId));
  const harness = useHarness(agent.data?.definition.kind);
  const harnesses = useHarnesses();
  if (agent.isPending || (agent.data && !harness && harnesses.isPending))
    return <Loading />;
  if (!hasCommand(harness, "goal")) {
    return <Navigate to="/agents/$agentId" params={{ agentId }} replace />;
  }
  return (
    <>
      <Intro id="goal" />
      <GoalPanel agentId={agentId} />
    </>
  );
}
