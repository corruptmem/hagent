import { useQuery } from "@tanstack/react-query";
import { Navigate } from "@tanstack/react-router";
import { agentQuery } from "../../api/queries";
import { Intro } from "../../components/helpText";
import { Loading } from "../../components/ui";
import { GoalPanel } from "./Goal";

/**
 * The Goal tab of a code agent (TASK-145): the goal, its done criteria,
 * its status, the last verdict and the milestones. Only a code agent has a
 * goal. For another agent, the tab opens the definition. It waits for the
 * agent kind, so that such an agent sends no goal request.
 */
export function GoalTab({ agentId }: { agentId: string }) {
  const agent = useQuery(agentQuery(agentId));
  if (agent.isPending) return <Loading />;
  if (agent.data?.definition.kind !== "code") {
    return <Navigate to="/agents/$agentId" params={{ agentId }} replace />;
  }
  return (
    <>
      <Intro id="goal" />
      <GoalPanel agentId={agentId} />
    </>
  );
}
