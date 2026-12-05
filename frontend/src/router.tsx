import { useQuery, type QueryClient } from "@tanstack/react-query";
import {
  Navigate,
  createRootRouteWithContext,
  createRoute,
  createRouter,
  redirect,
  type RouterHistory,
} from "@tanstack/react-router";
import { PageHeader } from "./components/ui";
import { AgentShell, Shell } from "./screens/Shell";
import { AgentsList } from "./screens/AgentsList";
import { DefinitionView } from "./screens/definition/DefinitionView";
import { NewAgent } from "./screens/definition/NewAgent";
import { TestPanel } from "./screens/TestPanel";
import { Chat } from "./screens/Chat";
import { Workspace } from "./screens/Workspace";
import { CodeView, type CodeSection } from "./screens/CodeView";
import { Requests } from "./screens/Requests";
import { GoalTab } from "./screens/chat/GoalTab";
import { Outputs } from "./screens/outputs/Outputs";
import { PipelineOnly } from "./screens/PipelineOnly";
import { agentQuery } from "./api/queries";
import { Loading } from "./components/ui";
import { Versions } from "./screens/Versions";
import { Pipeline } from "./screens/Pipeline";
import { Settings } from "./screens/Settings";
import { KnowledgeList } from "./screens/knowledge/KnowledgeList";
import { StoreView } from "./screens/knowledge/StoreView";
import { SkillView } from "./screens/skills/SkillView";
import { SkillsList } from "./screens/skills/SkillsList";
import { InspectShell } from "./screens/inspect/common";
import { Invocations } from "./screens/inspect/Invocations";
import { Trace } from "./screens/inspect/Trace";
import { RuleView, Rules } from "./screens/inspect/Rules";
import { Triggers } from "./screens/inspect/Triggers";
import { Permissions } from "./screens/inspect/Permissions";
import { Changes } from "./screens/inspect/Changes";
import { Cost } from "./screens/inspect/Cost";
import { ApprovalView, Approvals } from "./screens/inspect/Approvals";
import { isInvocationId } from "./api/invocationId";

interface RouterContext {
  queryClient: QueryClient;
}

const rootRoute = createRootRouteWithContext<RouterContext>()({
  component: Shell,
  notFoundComponent: () => <p>The page does not exist.</p>,
});

const indexRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/",
  beforeLoad: () => {
    // eslint-disable-next-line @typescript-eslint/only-throw-error
    throw redirect({ to: "/agents" });
  },
});

const agentsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/agents",
  component: AgentsList,
});

const newAgentRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/agents/new",
  component: () => (
    <section>
      <PageHeader title="New agent" />
      <NewAgent />
    </section>
  ),
});

const agentRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/agents/$agentId",
  component: AgentShell,
});

const agentDefinitionRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/",
  component: function AgentDefinitionPage() {
    const { agentId } = agentDefinitionRoute.useParams();
    return <DefinitionView agentId={agentId} />;
  },
});

const agentVersionsRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/versions",
  component: function AgentVersionsPage() {
    const { agentId } = agentVersionsRoute.useParams();
    return (
      <PipelineOnly>
        <Versions agentId={agentId} />
      </PipelineOnly>
    );
  },
});

// The agent-owned pipeline (task-51.6). Not an inspect tab: the inspect
// area has no pipeline screen.
const agentPipelineRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/pipeline",
  component: function AgentPipelinePage() {
    const { agentId } = agentPipelineRoute.useParams();
    return (
      <PipelineOnly>
        <Pipeline agentId={agentId} />
      </PipelineOnly>
    );
  },
});

const agentTestRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/test",
  component: function AgentTestPage() {
    const { agentId } = agentTestRoute.useParams();
    return <TestPanel agentId={agentId} />;
  },
});

// The chat with the agent. Each agent has one chat.
const agentChatRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/chat",
  component: function AgentChatPage() {
    const { agentId } = agentChatRoute.useParams();
    return <Chat agentId={agentId} />;
  },
});

// The analysis workspace of the agent (task-35) as a file explorer
// (task-45). `path` is the open folder and `file` the selected file.
// A hand-written URL can give a number ("?path=2026"), so take that too.
function searchText(value: unknown): string | undefined {
  if (typeof value === "number") return String(value);
  return typeof value === "string" && value ? value : undefined;
}

const agentWorkspaceRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/workspace",
  validateSearch: placeSearch,
  component: function AgentWorkspacePage() {
    const { agentId } = agentWorkspaceRoute.useParams();
    const search = agentWorkspaceRoute.useSearch();
    const navigate = agentWorkspaceRoute.useNavigate();
    const agent = useQuery(agentQuery(agentId));
    // A code agent has no analysis workspace: its repository replaces it
    // (TASK-66.13.1). Wait for the kind, so that no workspace request runs.
    if (agent.isPending) return <Loading />;
    if (agent.data?.definition.kind === "code") {
      return (
        <Navigate to="/agents/$agentId/code" params={{ agentId }} replace />
      );
    }
    return (
      <Workspace
        agentId={agentId}
        path={searchText(search.path) ?? ""}
        file={searchText(search.file) ?? null}
        onOpen={(place) => {
          const next: { path?: string; file?: string } = {};
          if (place.path) next.path = place.path;
          if (place.file) next.file = place.file;
          void navigate({ search: next });
        }}
      />
    );
  },
});

/** The search of the Code view: the part, the folder, the file and the
 * commit. */
function codeSearch(search: Record<string, unknown>): {
  view?: CodeSection;
  path?: string;
  file?: string;
  commit?: string;
} {
  const result: {
    view?: CodeSection;
    path?: string;
    file?: string;
    commit?: string;
  } = {};
  const view = search.view;
  if (view === "commits" || view === "changes") result.view = view;
  const place = placeSearch(search);
  if (place.path) result.path = place.path;
  if (place.file) result.file = place.file;
  const commit = search.commit;
  if (
    typeof commit === "string" &&
    /^([0-9a-f]{40}|[0-9a-f]{64})$/.test(commit)
  )
    result.commit = commit;
  return result;
}

// The repository of a code agent, read-only (TASK-66.13.1). It replaces
// the workspace tab for a code agent.
const agentCodeRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/code",
  validateSearch: codeSearch,
  component: function AgentCodePage() {
    const { agentId } = agentCodeRoute.useParams();
    const search = agentCodeRoute.useSearch();
    const navigate = agentCodeRoute.useNavigate();
    return (
      <CodeView
        agentId={agentId}
        place={{
          view: search.view ?? "files",
          path: search.path ?? "",
          file: search.file ?? null,
          commit: search.commit ?? null,
        }}
        onOpen={(place) => {
          const next: ReturnType<typeof codeSearch> = {};
          if (place.view !== "files") next.view = place.view;
          if (place.path) next.path = place.path;
          if (place.file) next.file = place.file;
          if (place.commit) next.commit = place.commit;
          void navigate({ search: next });
        }}
      />
    );
  },
});

// The goal and the milestones of a code agent (TASK-145).
const agentGoalRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/goal",
  component: function AgentGoalPage() {
    const { agentId } = agentGoalRoute.useParams();
    return <GoalTab agentId={agentId} />;
  },
});

// The change requests of a code agent (TASK-66.9.1). `?request=<ID>`
// opens one request.
const agentRequestsRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/requests",
  validateSearch: (search: Record<string, unknown>): { request?: string } => {
    const value = search.request;
    return typeof value === "string" && /^[0-9a-f]{32}$/.test(value)
      ? { request: value }
      : {};
  },
  component: function AgentRequestsPage() {
    const { agentId } = agentRequestsRoute.useParams();
    const search = agentRequestsRoute.useSearch();
    const navigate = agentRequestsRoute.useNavigate();
    return (
      <Requests
        agentId={agentId}
        selected={search.request ?? null}
        onSelect={(request) => {
          void navigate({ search: request ? { request } : {} });
        }}
      />
    );
  },
});

/** `?trace=<invocation ID>` opens the trace in the side panel. */
function traceSearch(search: Record<string, unknown>): {
  trace?: string | undefined;
} {
  const trace = search.trace;
  // An explicit undefined drops a value that is not an invocation ID. A
  // conversation turn has an ID of another form (TASK-101).
  return { trace: isInvocationId(trace) ? trace : undefined };
}

// The inspect screens as tabs of the agent view. `AgentShell` gives them
// the agent, so they show only its data and link inside the agent view.

const agentInvocationsRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/invocations",
  validateSearch: traceSearch,
  component: function AgentInvocationsPage() {
    const { trace } = agentInvocationsRoute.useSearch();
    return <Invocations traceId={trace} />;
  },
});

const agentTraceRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/invocations/$invocationId",
  component: function AgentTracePage() {
    const { invocationId } = agentTraceRoute.useParams();
    return <Trace key={invocationId} invocationId={invocationId} />;
  },
});

const agentRulesRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/rules",
  component: function AgentRulesPage() {
    return (
      <PipelineOnly>
        <Rules />
      </PipelineOnly>
    );
  },
});

const agentRuleRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/rules/$ruleId",
  component: function AgentRulePage() {
    const { agentId, ruleId } = agentRuleRoute.useParams();
    return (
      <PipelineOnly>
        <RuleView key={ruleId} agentId={agentId} ruleId={ruleId} />
      </PipelineOnly>
    );
  },
});

const agentTriggersRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/triggers",
  component: Triggers,
});

// The Triggers tab replaced the Schedules tab (TASK-160). Old links go to
// the Triggers tab.
const agentSchedulesRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/schedules",
  beforeLoad: ({ params }) => {
    // eslint-disable-next-line @typescript-eslint/only-throw-error
    throw redirect({
      to: "/agents/$agentId/triggers",
      params: { agentId: params.agentId },
    });
  },
});

const agentPermissionsRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/permissions",
  component: Permissions,
});

// The Outputs tab (TASK-111). `?output=<key>` opens the history of one
// output.
const agentOutputsRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/outputs",
  validateSearch: (search: Record<string, unknown>): { output?: string } => {
    const value = search.output;
    return typeof value === "string" && /^[a-z][a-z0-9_]{0,47}$/.test(value)
      ? { output: value }
      : {};
  },
  component: function AgentOutputsPage() {
    const { agentId } = agentOutputsRoute.useParams();
    const search = agentOutputsRoute.useSearch();
    const navigate = agentOutputsRoute.useNavigate();
    return (
      <Outputs
        agentId={agentId}
        selected={search.output ?? null}
        onSelect={(output) => {
          void navigate({ search: output ? { output } : {} });
        }}
      />
    );
  },
});

// The Outputs tab replaced the "Changes to HA" tab of an agent (TASK-111).
// Old links go to the Outputs tab.
const agentChangesRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/changes",
  beforeLoad: ({ params }) => {
    // eslint-disable-next-line @typescript-eslint/only-throw-error
    throw redirect({
      to: "/agents/$agentId/outputs",
      params: { agentId: params.agentId },
    });
  },
});

const agentCostRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/cost",
  component: Cost,
});

const agentApprovalsRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/approvals",
  component: Approvals,
});

const agentApprovalRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/approvals/$approvalId",
  component: function AgentApprovalPage() {
    const { approvalId } = agentApprovalRoute.useParams();
    return <ApprovalView key={approvalId} approvalId={approvalId} />;
  },
});

const skillsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/skills",
  component: SkillsList,
});

const skillRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/skills/$skillId",
  component: function SkillPage() {
    const { skillId } = skillRoute.useParams();
    return <SkillView key={skillId} skillId={skillId} />;
  },
});

const knowledgeRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/knowledge",
  component: KnowledgeList,
});

/** The open folder and the selected file of an explorer in the URL. */
function placeSearch(search: Record<string, unknown>): {
  path?: string;
  file?: string;
} {
  const result: { path?: string; file?: string } = {};
  // A hand-written "docs/" or "a//b" has empty parts, which no route
  // permits: drop them.
  const clean = (value: string | undefined) =>
    value?.split("/").filter(Boolean).join("/");
  const path = clean(searchText(search.path));
  const file = clean(searchText(search.file));
  if (path) result.path = path;
  if (file) result.file = file;
  return result;
}

// One store as a file explorer (task-49), with the same search as the
// workspace: `path` is the open folder and `file` the selected item.
const storeRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/knowledge/$storeId",
  validateSearch: placeSearch,
  component: function StorePage() {
    const { storeId } = storeRoute.useParams();
    const search = storeRoute.useSearch();
    const navigate = storeRoute.useNavigate();
    return (
      <StoreView
        key={storeId}
        storeId={storeId}
        path={searchText(search.path) ?? ""}
        file={searchText(search.file) ?? null}
        onOpen={(place) => {
          const next: { path?: string; file?: string } = {};
          if (place.path) next.path = place.path;
          if (place.file) next.file = place.file;
          void navigate({ search: next });
        }}
      />
    );
  },
});

const settingsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/settings",
  component: Settings,
});

const inspectRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/inspect",
  component: InspectShell,
});

const inspectIndexRoute = createRoute({
  getParentRoute: () => inspectRoute,
  path: "/",
  beforeLoad: () => {
    // eslint-disable-next-line @typescript-eslint/only-throw-error
    throw redirect({ to: "/inspect/invocations" });
  },
});

const invocationsRoute = createRoute({
  getParentRoute: () => inspectRoute,
  path: "/invocations",
  validateSearch: traceSearch,
  component: function InvocationsPage() {
    const { trace } = invocationsRoute.useSearch();
    return <Invocations traceId={trace} />;
  },
});

const traceRoute = createRoute({
  getParentRoute: () => inspectRoute,
  path: "/invocations/$invocationId",
  component: function TracePage() {
    const { invocationId } = traceRoute.useParams();
    return <Trace key={invocationId} invocationId={invocationId} />;
  },
});

const rulesRoute = createRoute({
  getParentRoute: () => inspectRoute,
  path: "/rules",
  component: Rules,
});

const ruleRoute = createRoute({
  getParentRoute: () => inspectRoute,
  path: "/rules/$agentId/$ruleId",
  component: function RulePage() {
    const { agentId, ruleId } = ruleRoute.useParams();
    return <RuleView key={ruleId} agentId={agentId} ruleId={ruleId} />;
  },
});

const triggersRoute = createRoute({
  getParentRoute: () => inspectRoute,
  path: "/triggers",
  component: Triggers,
});

const schedulesRoute = createRoute({
  getParentRoute: () => inspectRoute,
  path: "/schedules",
  beforeLoad: () => {
    // eslint-disable-next-line @typescript-eslint/only-throw-error
    throw redirect({ to: "/inspect/triggers" });
  },
});

const permissionsRoute = createRoute({
  getParentRoute: () => inspectRoute,
  path: "/permissions",
  component: Permissions,
});

const changesRoute = createRoute({
  getParentRoute: () => inspectRoute,
  path: "/changes",
  component: Changes,
});

const costRoute = createRoute({
  getParentRoute: () => inspectRoute,
  path: "/cost",
  component: Cost,
});

const approvalsRoute = createRoute({
  getParentRoute: () => inspectRoute,
  path: "/approvals",
  component: Approvals,
});

const approvalRoute = createRoute({
  getParentRoute: () => inspectRoute,
  path: "/approvals/$approvalId",
  component: function ApprovalPage() {
    const { approvalId } = approvalRoute.useParams();
    return <ApprovalView key={approvalId} approvalId={approvalId} />;
  },
});

export const routeTree = rootRoute.addChildren([
  indexRoute,
  agentsRoute,
  newAgentRoute,
  agentRoute.addChildren([
    agentDefinitionRoute,
    agentVersionsRoute,
    agentPipelineRoute,
    agentTestRoute,
    agentChatRoute,
    agentWorkspaceRoute,
    agentCodeRoute,
    agentGoalRoute,
    agentRequestsRoute,
    agentInvocationsRoute,
    agentTraceRoute,
    agentRulesRoute,
    agentRuleRoute,
    agentTriggersRoute,
    agentSchedulesRoute,
    agentPermissionsRoute,
    agentOutputsRoute,
    agentChangesRoute,
    agentCostRoute,
    agentApprovalsRoute,
    agentApprovalRoute,
  ]),
  knowledgeRoute,
  storeRoute,
  skillsRoute,
  skillRoute,
  inspectRoute.addChildren([
    inspectIndexRoute,
    invocationsRoute,
    traceRoute,
    rulesRoute,
    ruleRoute,
    triggersRoute,
    schedulesRoute,
    permissionsRoute,
    changesRoute,
    costRoute,
    approvalsRoute,
    approvalRoute,
  ]),
  settingsRoute,
]);

export function makeRouter(
  queryClient: QueryClient,
  basepath: string,
  history?: RouterHistory,
) {
  return createRouter({
    routeTree,
    basepath: basepath || "/",
    context: { queryClient },
    defaultPreload: false,
    ...(history ? { history } : {}),
  });
}

declare module "@tanstack/react-router" {
  interface Register {
    router: ReturnType<typeof makeRouter>;
  }
}
