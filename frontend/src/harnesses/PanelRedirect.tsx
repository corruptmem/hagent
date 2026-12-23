import { Navigate } from "@tanstack/react-router";
import { Loading } from "../components/ui";
import { useAgentHarness } from "./descriptors";
import { tabPanelsOf, type TabPanels } from "./registry";

/** Opens the chat with the panel that the harness of the agent names. */
export function PanelRedirect({
  agentId,
  panel,
}: {
  agentId: string;
  panel: keyof TabPanels;
}) {
  const { kind, settled } = useAgentHarness(agentId);
  // Wait for the kind of the agent: it picks the panel.
  if (kind === undefined && !settled) return <Loading />;
  const view = tabPanelsOf(kind)?.[panel];
  return (
    <Navigate
      to="/agents/$agentId/chat"
      params={{ agentId }}
      search={view ? { view } : {}}
      replace
    />
  );
}
