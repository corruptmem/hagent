import { useIsFetching, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, Outlet, useParams } from "@tanstack/react-router";
import { agentQuery } from "../api/queries";
import { AskAdmin } from "../components/AskAdmin";
import { PageHeader, StatusChip, Tabs } from "../components/ui";
import { ADMIN, NOTES } from "../help";
import { useChangeEvents } from "../events";
import { InspectAgentScope } from "./inspect/common";
import type { InspectTab } from "./inspect/scope";

/** The inspect tabs of the agent view, in the order of the inspect area. */
const AGENT_INSPECT_TABS: [InspectTab, string][] = [
  ["invocations", "Invocations"],
  ["rules", "Rules"],
  ["schedules", "Schedules"],
  ["permissions", "Permissions"],
  ["changes", "Changes to HA"],
  ["cost", "Cost"],
  ["approvals", "Approvals"],
];

/** The page frame: navigation and the change-event status. */
export function Shell() {
  const events = useChangeEvents();
  return (
    <div className="shell">
      <nav className="sidebar" aria-label="Main">
        <div className="sidebar-inner">
          <span className="brand">hagent</span>
          <div className="nav-links scroll-x">
            <Link to="/agents" activeProps={{ className: "active" }}>
              Agents
            </Link>
            <Link to="/knowledge" activeProps={{ className: "active" }}>
              Knowledge
            </Link>
            <Link to="/skills" activeProps={{ className: "active" }}>
              Skills
            </Link>
            <Link to="/inspect" activeProps={{ className: "active" }}>
              Inspect
            </Link>
            <Link to="/settings" activeProps={{ className: "active" }}>
              Settings
            </Link>
          </div>
          <div className="sidebar-foot">
            <RefreshButton />
            <span className={`status ${events}`} title="Change events">
              {events === "open" ? "live" : events}
            </span>
          </div>
        </div>
      </nav>
      <main>
        <div className="content">
          <Outlet />
        </div>
      </main>
    </div>
  );
}

/**
 * Reload the data of the current view without a page reload (task-39).
 * A browser refresh reloads the whole HA page instead.
 */
function RefreshButton() {
  const queryClient = useQueryClient();
  const fetching = useIsFetching() > 0;
  return (
    <button
      type="button"
      className="refresh"
      title={NOTES.refresh}
      disabled={fetching}
      onClick={() => {
        void queryClient.invalidateQueries();
      }}
    >
      {fetching ? "Loading" : "Refresh"}
    </button>
  );
}

/** The frame of one agent, with its tabs. */
export function AgentShell() {
  const { agentId } = useParams({ from: "/agents/$agentId" });
  const agent = useQuery(agentQuery(agentId));
  return (
    <section>
      <PageHeader
        title={
          <>
            {agent.data?.name ?? "Agent"}{" "}
            {agent.data && !agent.data.enabled ? (
              <StatusChip>off</StatusChip>
            ) : null}
            {agent.data?.builtin ? (
              <StatusChip tone="info" title={ADMIN.builtinTitle}>
                {ADMIN.builtinMark}
              </StatusChip>
            ) : null}
          </>
        }
      >
        <AskAdmin about={{ kind: "agent", agentId }} />
      </PageHeader>
      <Tabs label="Agent">
        <Link
          to="/agents/$agentId"
          params={{ agentId }}
          activeOptions={{ exact: true }}
          activeProps={{ className: "active" }}
        >
          Definition
        </Link>
        <Link
          to="/agents/$agentId/versions"
          params={{ agentId }}
          activeProps={{ className: "active" }}
        >
          Versions
        </Link>
        <Link
          to="/agents/$agentId/pipeline"
          params={{ agentId }}
          activeProps={{ className: "active" }}
        >
          Pipeline
        </Link>
        <Link
          to="/agents/$agentId/test"
          params={{ agentId }}
          activeProps={{ className: "active" }}
        >
          Test
        </Link>
        <Link
          to="/agents/$agentId/chat"
          params={{ agentId }}
          activeProps={{ className: "active" }}
        >
          Chat
        </Link>
        <Link
          to="/agents/$agentId/workspace"
          params={{ agentId }}
          activeProps={{ className: "active" }}
        >
          Workspace
        </Link>
        {AGENT_INSPECT_TABS.map(([tab, label]) => (
          <Link
            key={tab}
            to={`/agents/$agentId/${tab}`}
            params={{ agentId }}
            activeProps={{ className: "active" }}
          >
            {label}
          </Link>
        ))}
      </Tabs>
      <InspectAgentScope agentId={agentId}>
        <Outlet />
      </InspectAgentScope>
    </section>
  );
}
