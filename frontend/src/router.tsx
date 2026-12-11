import { Suspense } from "react";
import type { QueryClient } from "@tanstack/react-query";
import {
  Navigate,
  createRootRouteWithContext,
  createRoute,
  createRouter,
  redirect,
  type RouterHistory,
} from "@tanstack/react-router";
import { AgentShell, Shell } from "./screens/Shell";
import { AgentsList } from "./screens/AgentsList";
import { Chat } from "./screens/Chat";
import type { CodeSection } from "./screens/CodeView";
import { HarnessTab } from "./screens/HarnessTab";
import { api } from "./api/client";
import { harnessesQuery } from "./api/queries";
import "./harnesses";
import { NewAgentScreen, NewDefaultAgent } from "./harnesses/NewAgentScreen";
import { prefetchChat } from "./api/prefetch";
import { hasTab, useAgentHarness } from "./harnesses/descriptors";
import { harnessScreen, tabPanelsOf } from "./harnesses/registry";
import { ErrorMessage } from "./components/ErrorMessage";
import { Loading, PagePending } from "./components/ui";
import { isInvocationId } from "./api/invocationId";
import {
  CodeView,
  KnowledgeList,
  Pipeline,
  Report,
  RuleView,
  Rules,
  Settings,
  Health,
  SkillView,
  SkillsList,
  StoreView,
  Trace,
  Versions,
  Workspace,
} from "./lazyScreens";
import { chatSearch, type ChatView } from "./screens/chat/views";

interface RouterContext {
  queryClient: QueryClient;
}

const rootRoute = createRootRouteWithContext<RouterContext>()({
  // The harness descriptors pick the views of each agent (TASK-208.3).
  // Start their request at once, next to the first request of the screen.
  loader: ({ context }) => {
    context.queryClient.query(harnessesQuery()).catch(() => undefined);
  },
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

// The New agent button opens the creation screen of a harness
// (TASK-208.3). `/agents/new` opens the one of the main part.
const newAgentRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/agents/new",
  component: NewDefaultAgent,
});

const newAgentKindRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/agents/new/$kind",
  component: function NewAgentKindPage() {
    const { kind } = newAgentKindRoute.useParams();
    return <NewAgentScreen kind={kind} />;
  },
});

const agentRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/agents/$agentId",
  component: AgentShell,
});

// The agent opens on its chat (TASK-161). The definition is the
// /definition view of the chat.
const agentIndexRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/",
  beforeLoad: ({ params }) => {
    // eslint-disable-next-line @typescript-eslint/only-throw-error
    throw redirect({
      to: "/agents/$agentId/chat",
      params: { agentId: params.agentId },
    });
  },
});

/**
 * A route of a removed tab (TASK-161). It opens the chat of the agent,
 * with the slash-command view that replaced the tab, or the report.
 */
function movedRoute(path: string, view: ChatView | "report" | null) {
  return createRoute({
    getParentRoute: () => agentRoute,
    path,
    beforeLoad: ({ params, search }) => {
      if (view === "report") {
        // eslint-disable-next-line @typescript-eslint/only-throw-error
        throw redirect({
          to: "/agents/$agentId/report",
          params: { agentId: params.agentId },
        });
      }
      const output = (search as { output?: unknown }).output;
      // eslint-disable-next-line @typescript-eslint/only-throw-error
      throw redirect({
        to: "/agents/$agentId/chat",
        params: { agentId: params.agentId },
        search: !view
          ? {}
          : view === "outputs" && typeof output === "string"
            ? { view, output }
            : { view },
      });
    },
  });
}

const agentVersionsRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/versions",
  component: function AgentVersionsPage() {
    const { agentId } = agentVersionsRoute.useParams();
    // A harness with no tabs keeps its versions in its Code panel
    // (TASK-231.10).
    const panels = tabPanelsOf(useAgentHarness(agentId).kind);
    if (panels)
      return (
        <Navigate
          to="/agents/$agentId/chat"
          params={{ agentId }}
          search={{ view: panels.code }}
          replace
        />
      );
    return (
      <HarnessTab tab="versions">
        <Versions agentId={agentId} />
      </HarnessTab>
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
      <HarnessTab tab="pipeline">
        <Pipeline agentId={agentId} />
      </HarnessTab>
    );
  },
});

// The chat with the agent. Each agent has one chat.
// `?view=<name>` opens a slash-command view (TASK-161).
const agentChatRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/chat",
  validateSearch: chatSearch,
  // Start the conversation request with the agent request (TASK-185).
  // The loader does not wait for it.
  loader: ({ context, params }) => {
    prefetchChat(context.queryClient, params.agentId);
  },
  component: function AgentChatPage() {
    const { agentId } = agentChatRoute.useParams();
    const { view, output } = agentChatRoute.useSearch();
    const navigate = agentChatRoute.useNavigate();
    return (
      <Chat
        key={agentId}
        agentId={agentId}
        view={view ?? null}
        output={output ?? null}
        onView={(next) => {
          void navigate({
            search: next ? { view: next } : {},
            replace: true,
          });
        }}
        onOutput={(next) => {
          void navigate({
            search: next
              ? { view: "outputs", output: next }
              : { view: "outputs" },
          });
        }}
      />
    );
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
    const { harness, settled, error } = useAgentHarness(agentId);
    // An agent with a repository has no analysis workspace: its
    // repository replaces it (TASK-66.13.1). Wait for the harness, so that
    // no workspace request runs.
    if (!harness && !settled) return <Loading />;
    if (!harness && error) return <ErrorMessage error={error} />;
    if (hasTab(harness, "repository")) {
      return (
        <Navigate to="/agents/$agentId/code" params={{ agentId }} replace />
      );
    }
    return (
      <HarnessTab tab="workspace">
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
      </HarnessTab>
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
  if (view === "commits" || view === "changes" || view === "guarded")
    result.view = view;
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
    const { harness, settled, error } = useAgentHarness(agentId);
    // The Code tab shows the repository when the harness has it, else the
    // first screen that the harness registers for one of its tabs
    // (TASK-210.7), else the pipeline (TASK-208.3).
    if (!harness && !settled) return <Loading />;
    if (!harness && error) return <ErrorMessage error={error} />;
    // A harness with no tabs shows the content of the tab in a chat panel
    // (TASK-231.10).
    const panels = tabPanelsOf(harness?.kind);
    if (panels)
      return (
        <Navigate
          to="/agents/$agentId/chat"
          params={{ agentId }}
          search={{ view: panels.code }}
          replace
        />
      );
    const own = harness?.tabs.find((tab) => harnessScreen(harness.kind, tab));
    const Screen = own ? harnessScreen(harness?.kind, own) : undefined;
    if (harness && own && Screen && !hasTab(harness, "repository"))
      return (
        <HarnessTab tab={own}>
          <Suspense fallback={<Loading />}>
            <Screen agentId={agentId} />
          </Suspense>
        </HarnessTab>
      );
    if (harness && !hasTab(harness, "repository"))
      return (
        <HarnessTab tab="pipeline">
          <Pipeline agentId={agentId} />
        </HarnessTab>
      );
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

/** `?trace=<invocation ID>` opens the trace in the side panel. */
function traceSearch(search: Record<string, unknown>): {
  trace?: string | undefined;
} {
  const trace = search.trace;
  // An explicit undefined drops a value that is not an invocation ID. A
  // conversation turn has an ID of another form (TASK-101).
  return { trace: isInvocationId(trace) ? trace : undefined };
}

// The report of the agent (TASK-161): invocations and cost in one tab.
// `?trace=<id>` opens a trace in the side panel.
const agentReportRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/report",
  validateSearch: traceSearch,
  component: function AgentReportPage() {
    const { agentId } = agentReportRoute.useParams();
    const { trace } = agentReportRoute.useSearch();
    const { kind, settled } = useAgentHarness(agentId);
    // A harness with no tabs shows the report in a chat panel, and a trace
    // on its own page (TASK-231.10).
    const panels = tabPanelsOf(kind);
    if (panels && trace)
      return (
        <Navigate
          to="/agents/$agentId/invocations/$invocationId"
          params={{ agentId, invocationId: trace }}
          replace
        />
      );
    if (panels)
      return (
        <Navigate
          to="/agents/$agentId/chat"
          params={{ agentId }}
          search={{ view: panels.report }}
          replace
        />
      );
    if (kind === undefined && !settled) return <Loading />;
    return <Report agentId={agentId} traceId={trace} />;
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
      <HarnessTab tab="rules">
        <Rules />
      </HarnessTab>
    );
  },
});

const agentRuleRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/rules/$ruleId",
  component: function AgentRulePage() {
    const { agentId, ruleId } = agentRuleRoute.useParams();
    return (
      <HarnessTab tab="rules">
        <RuleView key={ruleId} agentId={agentId} ruleId={ruleId} />
      </HarnessTab>
    );
  },
});

const agentMovedRoutes = [
  movedRoute("/goal", "goal"),
  movedRoute("/outputs", "outputs"),
  movedRoute("/changes", "outputs"),
  movedRoute("/schedules", "triggers"),
  movedRoute("/triggers", "triggers"),
  movedRoute("/permissions", "permissions"),
  movedRoute("/definition", "definition"),
  movedRoute("/test", null),
  movedRoute("/requests", null),
  movedRoute("/approvals", null),
  movedRoute("/approvals/$approvalId", null),
  movedRoute("/invocations", "report"),
  movedRoute("/cost", "report"),
];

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

/** The old URL of a settings tab: `/settings?tab=<scope>` (TASK-208.4). */
function settingsSearch(search: Record<string, unknown>): { tab?: string } {
  const tab = searchText(search.tab);
  return tab ? { tab } : {};
}

// The settings (TASK-231.4). Each page has the URL
// `/settings/<scope>/<page>`. A URL with no page, or with an unknown one,
// opens the first page of the scope (see `Settings`).
const settingsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/settings",
  validateSearch: settingsSearch,
  beforeLoad: ({ search }) => {
    // eslint-disable-next-line @typescript-eslint/only-throw-error
    throw search.tab
      ? redirect({ to: "/settings/$scope", params: { scope: search.tab } })
      : redirect({
          to: "/settings/$scope/$page",
          params: { scope: "general", page: "appearance" },
        });
  },
});

const settingsScopeRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/settings/$scope",
  component: Settings,
});

const settingsPageRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/settings/$scope/$page",
  component: Settings,
});

// The System health page (TASK-231.1).
const healthRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/health",
  component: Health,
});

// The inspect area is gone (TASK-161). Old links open the agent list.
const inspectRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/inspect/$",
  beforeLoad: () => {
    // eslint-disable-next-line @typescript-eslint/only-throw-error
    throw redirect({ to: "/agents" });
  },
});

// An old rule link opens the rule of the agent (review nit 5).
const inspectRuleRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/inspect/rules/$agentId/$ruleId",
  beforeLoad: ({ params }) => {
    // eslint-disable-next-line @typescript-eslint/only-throw-error
    throw redirect({
      to: "/agents/$agentId/rules/$ruleId",
      params: { agentId: params.agentId, ruleId: params.ruleId },
    });
  },
});

// An old trace link opens the trace in the agent of the invocation, else
// the agent list (review nit 5).
const inspectTraceRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/inspect/invocations/$invocationId",
  beforeLoad: async ({ params }) => {
    const agentId = await api
      .trace(params.invocationId)
      .then((t) => t.invocation.agent_id)
      .catch(() => null);
    // eslint-disable-next-line @typescript-eslint/only-throw-error
    throw agentId
      ? redirect({
          to: "/agents/$agentId/invocations/$invocationId",
          params: { agentId, invocationId: params.invocationId },
        })
      : redirect({ to: "/agents" });
  },
});

const inspectIndexRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/inspect",
  beforeLoad: () => {
    // eslint-disable-next-line @typescript-eslint/only-throw-error
    throw redirect({ to: "/agents" });
  },
});

export const routeTree = rootRoute.addChildren([
  indexRoute,
  agentsRoute,
  newAgentRoute,
  newAgentKindRoute,
  agentRoute.addChildren([
    agentIndexRoute,
    agentVersionsRoute,
    agentPipelineRoute,
    agentChatRoute,
    agentWorkspaceRoute,
    agentCodeRoute,
    agentReportRoute,
    agentTraceRoute,
    agentRulesRoute,
    agentRuleRoute,
    ...agentMovedRoutes,
  ]),
  knowledgeRoute,
  storeRoute,
  skillsRoute,
  skillRoute,
  inspectIndexRoute,
  inspectRuleRoute,
  inspectTraceRoute,
  inspectRoute,
  settingsRoute,
  settingsScopeRoute,
  settingsPageRoute,
  healthRoute,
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
    // A screen chunk that still loads (src/lazyScreens.ts, TASK-185).
    defaultPendingComponent: PagePending,
    ...(history ? { history } : {}),
  });
}

declare module "@tanstack/react-router" {
  interface Register {
    router: ReturnType<typeof makeRouter>;
  }
}
