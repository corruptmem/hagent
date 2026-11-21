import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { routerBasePath } from "./base";
import { makeRouter } from "./router";
import "./theme/tokens.css";
import "./styles.css";
import { startTheme } from "./theme/haTheme";

// Apply the HA theme before the first render, to prevent a flash of the
// wrong colours.
startTheme(window);

const queryClient = new QueryClient({
  defaultOptions: { queries: { refetchOnWindowFocus: false } },
});
const router = makeRouter(queryClient, routerBasePath());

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
