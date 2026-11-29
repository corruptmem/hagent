import { useIsFetching, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, Outlet, useLocation, useParams } from "@tanstack/react-router";
import { agentQuery } from "../api/queries";
import { AskAdmin } from "../components/AskAdmin";
import { PageHeader, StatusChip, TabGroup, Tabs } from "../components/ui";
import { ADMIN, NOTES } from "../help";
import { useChangeEvents } from "../events";
import { agentTabGroups, agentTabOf } from "./agentTabs";
import { InspectAgentScope } from "./inspect/common";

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
      aria-label={fetching ? "Loading" : "Refresh"}
      disabled={fetching}
      onClick={() => {
        void queryClient.invalidateQueries();
      }}
    >
      <span aria-hidden="true">↻</span>
      <span className="refresh-label">{fetching ? "Loading" : "Refresh"}</span>
    </button>
  );
}

/** The frame of one agent, with its location and its tabs. */
export function AgentShell() {
  const { agentId } = useParams({ from: "/agents/$agentId" });
  const agent = useQuery(agentQuery(agentId));
  const pathname = useLocation({ select: (l) => l.pathname });
  const place = agentTabOf(pathname, agentId);
  const name = agent.data?.name ?? "Agent";
  const chat = place?.label === "Chat";
  return (
    <section className={chat ? "agent-view agent-view-chat" : "agent-view"}>
      <nav className="breadcrumb" aria-label="Location">
        <Link to="/agents">Agents</Link>
        <span aria-hidden="true">›</span>
        <span>{name}</span>
        {place ? (
          <>
            <span aria-hidden="true">›</span>
            <span aria-current="page">{place.label}</span>
          </>
        ) : null}
      </nav>
      <PageHeader
        title={
          <>
            {name}{" "}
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
        {agentTabGroups(agent.data?.definition.kind).map((group) => (
          <TabGroup key={group.label} label={group.label}>
            {group.tabs.map(([path, label]) => (
              <Link
                key={path}
                to={path ? `/agents/$agentId/${path}` : "/agents/$agentId"}
                params={{ agentId }}
                activeOptions={{ exact: !path }}
                activeProps={{ className: "active" }}
              >
                {label}
              </Link>
            ))}
          </TabGroup>
        ))}
      </Tabs>
      <InspectAgentScope agentId={agentId}>
        <Outlet />
      </InspectAgentScope>
    </section>
  );
}
