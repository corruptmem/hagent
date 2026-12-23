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
import { api } from "./api/client";
import { harnessesQuery } from "./api/queries";
import "./harnesses";
import { NewAgentScreen, NewDefaultAgent } from "./harnesses/NewAgentScreen";
import { PanelRedirect } from "./harnesses/PanelRedirect";
import { isInvocationId } from "./api/invocationId";
import {
  KnowledgeList,
  Settings,
  Health,
  SkillView,
  SkillsList,
  StoreView,
  Trace,
} from "./lazyScreens";
import { chatSearch } from "./screens/chat/views";
import { PagePending } from "./components/ui";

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
 * A route of a removed tab (TASK-161). It opens the chat of the agent, with
 * the panel that replaced the tab.
 */
function movedRoute(path: string, view: string | null) {
  return createRoute({
    getParentRoute: () => agentRoute,
    path,
    beforeLoad: ({ params, search }) => {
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
    return <PanelRedirect agentId={agentId} panel="versions" />;
  },
});

// The chat with the agent. Each agent has one chat.
// `?view=<name>` opens a slash-command view (TASK-161).
const agentChatRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/chat",
  validateSearch: chatSearch,
  component: function AgentChatPage() {
    const { agentId } = agentChatRoute.useParams();
    const { view } = agentChatRoute.useSearch();
    const navigate = agentChatRoute.useNavigate();
    return (
      <Chat
        key={agentId}
        agentId={agentId}
        view={view ?? null}
        onView={(next) => {
          void navigate({
            search: next ? { view: next } : {},
            replace: true,
          });
        }}
      />
    );
  },
});

// A hand-written URL can give a number ("?path=2026"), so take that too.
function searchText(value: unknown): string | undefined {
  if (typeof value === "number") return String(value);
  return typeof value === "string" && value ? value : undefined;
}

/** `?trace=<invocation ID>` opens the trace. */
function traceSearch(search: Record<string, unknown>): {
  trace?: string | undefined;
} {
  const trace = search.trace;
  // An explicit undefined drops a value that is not an invocation ID.
  return { trace: isInvocationId(trace) ? trace : undefined };
}

// The report is a panel of the chat (TASK-231.10), and a trace has its own
// page.
const agentReportRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/report",
  validateSearch: traceSearch,
  component: function AgentReportPage() {
    const { agentId } = agentReportRoute.useParams();
    const { trace } = agentReportRoute.useSearch();
    if (trace)
      return (
        <Navigate
          to="/agents/$agentId/invocations/$invocationId"
          params={{ agentId, invocationId: trace }}
          replace
        />
      );
    return <PanelRedirect agentId={agentId} panel="report" />;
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

// The old Code tab: the versions panel replaced it (TASK-231.10).
const agentCodeRoute = createRoute({
  getParentRoute: () => agentRoute,
  path: "/code",
  component: function AgentCodePage() {
    const { agentId } = agentCodeRoute.useParams();
    return <PanelRedirect agentId={agentId} panel="versions" />;
  },
});

const agentMovedRoutes = [
  movedRoute("/outputs", "outputs"),
  movedRoute("/changes", "outputs"),
  movedRoute("/schedules", "triggers"),
  movedRoute("/triggers", "triggers"),
  movedRoute("/permissions", "permissions"),
  movedRoute("/definition", "definition"),
  movedRoute("/invocations", "report"),
  movedRoute("/cost", "report"),
  // The screens of the removed harnesses (TASK-255).
  movedRoute("/goal", null),
  movedRoute("/workspace", null),
  movedRoute("/test", null),
  movedRoute("/requests", null),
  movedRoute("/approvals", null),
  movedRoute("/approvals/$approvalId", null),
  movedRoute("/pipeline", null),
  movedRoute("/rules", null),
  movedRoute("/rules/$ruleId", null),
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

// One store as a file explorer (task-49): `path` is the open folder and `file` the selected item.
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

// An old rule link opens the chat of the agent: the rules went with the
// pipeline harness (TASK-255.3).
const inspectRuleRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/inspect/rules/$agentId/$ruleId",
  beforeLoad: ({ params }) => {
    // eslint-disable-next-line @typescript-eslint/only-throw-error
    throw redirect({
      to: "/agents/$agentId/chat",
      params: { agentId: params.agentId },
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
    agentCodeRoute,
    agentChatRoute,
    agentReportRoute,
    agentTraceRoute,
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
