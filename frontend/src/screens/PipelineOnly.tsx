import { useQuery } from "@tanstack/react-query";
import { Navigate, useParams } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { agentQuery } from "../api/queries";
import { Loading } from "../components/ui";

/**
 * A screen that only a pipeline agent has: the pipeline, the rules and the
 * definition versions (TASK-66.13.2, design-code-first section 18). For a
 * code agent, it opens the definition instead. It waits for the agent
 * kind, so that a code agent sends no request of the screen.
 */
export function PipelineOnly({ children }: { children: ReactNode }) {
  // The agent route is always active below it, also while a child route
  // changes.
  const { agentId } = useParams({ from: "/agents/$agentId" });
  const agent = useQuery(agentQuery(agentId));
  if (agent.isPending) return <Loading />;
  if (agent.data?.definition.kind === "code") {
    return <Navigate to="/agents/$agentId" params={{ agentId }} replace />;
  }
  return children;
}
