import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { routeReturn } from "./api/github";
import { routerBasePath } from "./base";
import { makeRouter } from "./router";
import { QUERY_DEFAULTS } from "./queryDefaults";
import { preloadScreens } from "./lazyScreens";
import "./theme/fonts.css";
import "./theme/tokens.css";
import "./styles.css";
import "./theme/motion.css";
import { startTheme } from "./theme/scheme";
import { screenFadeListener } from "./theme/motion";
import { screenChanged, watchTyping } from "./version";
import { openNotices } from "./push";
import { registerWorker } from "./worker";

// Select the light or dark scheme before the first render, to prevent a
// flash of the wrong colours.
startTheme(window);

const queryClient = new QueryClient({ defaultOptions: QUERY_DEFAULTS });
const basepath = routerBasePath();
// A return of GitHub opens the GitHub settings page (TASK-66.11.1).
routeReturn(window, basepath);
const router = makeRouter(queryClient, basepath);
router.subscribe("onResolved", screenFadeListener(window));
// TASK-267.3: an open page changes to a new version by itself.
watchTyping();
router.subscribe("onResolved", ({ pathChanged }) => {
  if (pathChanged) screenChanged();
});
// Not in the development server: its page must not depend on a worker.
if (import.meta.env.PROD) registerWorker();
// TASK-267.4: a tap on a notice opens the message in the open page.
openNotices((agentId, messageId) => {
  void (agentId === null
    ? router.navigate({ to: "/agents" })
    : router.navigate({
        to: "/agents/$agentId/chat",
        params: { agentId },
        search: messageId === null ? {} : { message: `post-${messageId}` },
      }));
});

const root = document.getElementById("root");
if (root) {
  createRoot(root).render(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    </StrictMode>,
  );
  // Load the other screens after the first view (TASK-185).
  if ("requestIdleCallback" in window)
    window.requestIdleCallback(preloadScreens, { timeout: 5000 });
  else setTimeout(preloadScreens, 2000);
}
