import { appUrl } from "./base";

/**
 * Register the service worker of the installed web app (`public/sw.js`,
 * TASK-267.3). A browser has none over plain HTTP, and the UI works without it.
 */
export function registerWorker(nav: Navigator = navigator): void {
  if (!("serviceWorker" in nav)) return;
  nav.serviceWorker
    .register(appUrl("sw.js"), {
      scope: appUrl("").pathname,
      // The browser always asks the app for the worker, so that an upgrade can
      // replace or remove it.
      updateViaCache: "none",
    })
    .catch((error: unknown) => {
      console.warn("no service worker:", error);
    });
}
