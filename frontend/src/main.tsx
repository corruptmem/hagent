import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { routerBasePath } from "./base";
import { restoreLastRoute, saveLastRoute } from "./lastRoute";
import { makeRouter } from "./router";
import "@fontsource-variable/inter";
import "@fontsource-variable/jetbrains-mono";
import "./theme/tokens.css";
import "./styles.css";
import "./theme/motion.css";
import { startTheme } from "./theme/haTheme";
import { screenFadeListener } from "./theme/motion";

// Select the light or dark scheme before the first render, to prevent a
// flash of the wrong colours.
startTheme(window);

const queryClient = new QueryClient({
  defaultOptions: { queries: { refetchOnWindowFocus: false } },
});
const basepath = routerBasePath();
// Open the last view again after a browser refresh (task-39).
restoreLastRoute(window, basepath);
const router = makeRouter(queryClient, basepath);
router.subscribe("onResolved", () => {
  saveLastRoute(window, basepath);
});
router.subscribe("onResolved", screenFadeListener(window));

const root = document.getElementById("root");
if (root) {
  createRoot(root).render(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>
    </StrictMode>,
  );
}
