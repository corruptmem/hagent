import { useNavigate } from "@tanstack/react-router";
import { createContext, useContext, useState } from "react";

/**
 * The agent of the agent view. `AgentShell` sets it around its tabs. Each
 * inspect screen then shows only the data of this agent, hides its agent
 * filter, and links inside the agent view. In the inspect area it is null.
 */
export const InspectAgent = createContext<string | null>(null);

/** The agent of the agent view, or null in the inspect area. */
export function useScopedAgent(): string | null {
  return useContext(InspectAgent);
}

/**
 * The agent filter of a screen. In the agent view, the value is the agent
 * of the view and the setter has no effect.
 */
export function useAgentFilter(): [string, (id: string) => void] {
  const scoped = useScopedAgent();
  const [agentId, setAgentId] = useState("");
  return [scoped ?? agentId, setAgentId];
}

/** The lists that `InspectListLink` opens (TASK-161). */
export type InspectTab = "rules" | "report" | "triggers";

/** Go to the rules of the agent. */
export function useOpenRules(): () => Promise<void> {
  const agentId = useScopedAgent();
  const navigate = useNavigate();
  return () =>
    agentId
      ? navigate({ to: "/agents/$agentId/rules", params: { agentId } })
      : navigate({ to: "/agents" });
}
