import { useQuery } from "@tanstack/react-query";
import { Link, Navigate, useParams } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { agentQuery } from "../api/queries";
import { Loading } from "../components/ui";

/**
 * A screen that only a pipeline agent has: the pipeline, the rules, the
 * definition versions and the workspace (TASK-66.13.2, design-code-first
 * section 18). For a code agent, it opens the definition view of the chat
 * instead (TASK-161). It waits for the agent kind, so that a code agent
 * sends no request of the screen. Above the screen, `PipelineNav` links
 * the four screens: the Code tab of a pipeline agent opens them.
 */
export function PipelineOnly({ children }: { children: ReactNode }) {
  // The agent route is always active below it, also while a child route
  // changes.
  const { agentId } = useParams({ from: "/agents/$agentId" });
  const agent = useQuery(agentQuery(agentId));
  if (agent.isPending) return <Loading />;
  if (agent.data?.definition.kind === "code") {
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
      <PipelineNav agentId={agentId} />
      {children}
    </>
  );
}

/** The screens of a pipeline agent below its Code tab. */
function PipelineNav({ agentId }: { agentId: string }) {
  const tab = { activeProps: { "aria-current": "page" as const } };
  return (
    <nav className="segmented pipeline-nav" aria-label="Pipeline">
      <Link
        to="/agents/$agentId/code"
        params={{ agentId }}
        activeOptions={{ includeSearch: false }}
        {...tab}
      >
        Pipeline
      </Link>
      <Link to="/agents/$agentId/rules" params={{ agentId }} {...tab}>
        Rules
      </Link>
      <Link to="/agents/$agentId/versions" params={{ agentId }} {...tab}>
        Versions
      </Link>
      <Link to="/agents/$agentId/workspace" params={{ agentId }} {...tab}>
        Workspace
      </Link>
    </nav>
  );
}
