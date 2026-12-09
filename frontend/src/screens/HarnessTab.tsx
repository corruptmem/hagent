import { useQuery } from "@tanstack/react-query";
import { Link, Navigate, useParams } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { agentQuery } from "../api/queries";
import type { HarnessDescriptor } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { Loading } from "../components/ui";
import { hasTab, useHarness, useHarnesses } from "../harnesses/descriptors";

/** The routes and labels of the harness screens below the Code tab
 * (`tabs` of a descriptor, TASK-208.3). */
const TABS: Record<string, { label: string; to: string }> = {
  pipeline: { label: "Pipeline", to: "/agents/$agentId/code" },
  rules: { label: "Rules", to: "/agents/$agentId/rules" },
  versions: { label: "Versions", to: "/agents/$agentId/versions" },
  workspace: { label: "Workspace", to: "/agents/$agentId/workspace" },
  repository: { label: "Code", to: "/agents/$agentId/code" },
};

/**
 * A screen that only some harnesses have: the descriptor of the harness
 * names it in `tabs` (TASK-66.13.2, TASK-208.3). For an agent of another
 * harness, it opens the definition view of the chat instead (TASK-161).
 * It waits for the agent and the descriptors, so that such an agent sends
 * no request of the screen. Above the screen, `HarnessNav` links the
 * screens of the harness when it has more than one.
 */
export function HarnessTab({
  tab,
  children,
}: {
  tab: string;
  children: ReactNode;
}) {
  // The agent route is always active below it, also while a child route
  // changes.
  const { agentId } = useParams({ from: "/agents/$agentId" });
  const agent = useQuery(agentQuery(agentId));
  const harnesses = useHarnesses();
  const harness = useHarness(agent.data?.definition.kind);
  if (agent.isPending || (agent.data && !harness && harnesses.isPending))
    return <Loading />;
  // With no descriptors, the screen cannot know the tabs of the harness.
  if (agent.data && !harness && !harnesses.data && harnesses.error)
    return <ErrorMessage error={harnesses.error} />;
  if (agent.data && !hasTab(harness, tab)) {
    return (
      <Navigate
        to="/agents/$agentId/chat"
        params={{ agentId }}
        search={{ view: "definition" }}
        replace
      />
    );
  }
  return (
    <>
      {harness ? <HarnessNav agentId={agentId} harness={harness} /> : null}
      {children}
    </>
  );
}

/** The screens of a harness below its Code tab. */
function HarnessNav({
  agentId,
  harness,
}: {
  agentId: string;
  harness: HarnessDescriptor;
}) {
  if (harness.tabs.length < 2) return null;
  const tab = { activeProps: { "aria-current": "page" as const } };
  return (
    <nav className="segmented pipeline-nav" aria-label={harness.title}>
      {harness.tabs.map((id, i) => {
        const found = TABS[id];
        if (!found) return null;
        return (
          <Link
            key={id}
            to={found.to}
            params={{ agentId }}
            // The first screen is the Code tab: its search holds the place
            // of the Code view.
            {...(i === 0 ? { activeOptions: { includeSearch: false } } : {})}
            {...tab}
          >
            {found.label}
          </Link>
        );
      })}
    </nav>
  );
}
