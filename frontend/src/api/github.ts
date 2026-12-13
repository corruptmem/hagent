import { queryOptions } from "@tanstack/react-query";
import { routerBasePath } from "../base";
import { request } from "./client";

// The GitHub connection of the installation (TASK-66.11.1, docs/api.md
// "GitHub connection"). The app pushes the repository of each code agent
// with a remote to GitHub with a private GitHub App. No route returns the
// App ID, the private key, the installation ID or a token.

/** GET api/github: the connection state. */
export interface GitHubState {
  connected: boolean;
  slug: string | null;
  owner: string | null;
  installed: boolean;
  /** The install page of the App, where the operator picks the
   * repositories. */
  manage_url: string | null;
  app_url: string | null;
}

/** POST api/github/connect: the target and the field of the manifest form. */
export interface GitHubConnect {
  action: string;
  manifest: string;
}

export const githubKey = ["github"] as const;

export const githubQuery = () =>
  queryOptions({
    queryKey: githubKey,
    queryFn: () => request<GitHubState>("GET", "api/github"),
  });

export const githubApi = {
  connect: (returnUrl: string, organization: string | null) =>
    request<GitHubConnect>("POST", "api/github/connect", {
      return_url: returnUrl,
      organization,
    }),
  created: (code: string, state: string) =>
    request<{ install_url: string; github: GitHubState }>(
      "POST",
      "api/github/created",
      { code, state },
    ),
  install: () => request<{ install_url: string }>("POST", "api/github/install"),
  installed: (installationId: string, state: string | null) =>
    request<GitHubState>("POST", "api/github/installed", {
      installation_id: installationId,
      state,
    }),
  disconnect: () => request<GitHubState>("DELETE", "api/github"),
};

// ------------------------------------------------------- return address

/** The top window when the UI runs in the Ingress frame of HA (same
 * origin), else null. */
function topWindow(win: Window): Window | null {
  try {
    const top = win.top;
    if (!top || top === win) return null;
    // A frame of another origin throws here.
    return top.location.href ? top : null;
  } catch {
    return null;
  }
}

/**
 * The address that GitHub sends the browser back to: the page of the top
 * window. Standalone: the UI origin and its base path. HA app install: the
 * Ingress panel of HA (the UI runs in its frame). The app accepts it only
 * on the origin of the request.
 */
export function returnAddress(win: Window = window): string {
  const top = topWindow(win);
  if (top) return top.location.origin + top.location.pathname;
  return `${win.location.origin}${routerBasePath()}/`;
}

/** A return of GitHub, read from the query of an address. */
export type GitHubReturn =
  | { kind: "created"; code: string; state: string }
  | { kind: "installed"; installationId: string; state: string | null };

const RETURN_KEYS = ["code", "state", "installation_id", "setup_action"];

/** The return of GitHub in `search`, or null. */
export function parseReturn(search: string): GitHubReturn | null {
  const params = new URLSearchParams(search);
  const installationId = params.get("installation_id");
  const state = params.get("state");
  if (installationId && /^[0-9]{1,20}$/.test(installationId)) {
    return { kind: "installed", installationId, state };
  }
  const code = params.get("code");
  if (code && state) return { kind: "created", code, state };
  return null;
}

/** Remove the keys of the return from the address of `win`, so that a
 * reload does not send the used state again. */
function clean(win: Window): void {
  const url = new URL(win.location.href);
  for (const key of RETURN_KEYS) url.searchParams.delete(key);
  win.history.replaceState(win.history.state, "", url.toString());
}

let pending: GitHubReturn | null = null;

/**
 * Find a return of GitHub: in the address of the UI (standalone), or in the
 * address of the top window (HA Ingress: HA may not pass the query on to
 * the frame). Keep it for the GitHub settings page and clean the address.
 * Return true when a return was found.
 */
export function takeReturn(win: Window = window): boolean {
  for (const candidate of [win, topWindow(win)]) {
    if (!candidate) continue;
    const found = parseReturn(candidate.location.search);
    if (found) {
      pending = found;
      try {
        clean(candidate);
      } catch {
        // The address stays; a second post of the state fails safely.
      }
      return true;
    }
  }
  return false;
}

/** The app path of the GitHub settings page. */
export const GITHUB_PAGE = "/settings/general/github";

/**
 * At the start of the UI: when GitHub sent the browser back, open the
 * GitHub settings page, which finishes the step. Return true then; the
 * caller does not restore the last view.
 */
export function routeReturn(win: Window, basepath: string): boolean {
  if (!takeReturn(win)) return false;
  win.history.replaceState(null, "", `${basepath}${GITHUB_PAGE}`);
  return true;
}

/** The kept return, until the page finishes it (`finishReturn`). */
export function pendingReturn(): GitHubReturn | null {
  return pending;
}

export function finishReturn(): void {
  pending = null;
}

/** Post the manifest form to GitHub in the top window. GitHub refuses to
 * show its pages in a frame. */
export function postManifest(connect: GitHubConnect, doc = document): void {
  const form = doc.createElement("form");
  form.method = "post";
  form.action = connect.action;
  form.target = "_top";
  const field = doc.createElement("input");
  field.type = "hidden";
  field.name = "manifest";
  field.value = connect.manifest;
  form.append(field);
  doc.body.append(form);
  form.submit();
  form.remove();
}

/** The navigation of the top window. Tests replace `go`. */
export const topNav = {
  go(url: string, win: Window = window): void {
    (topWindow(win) ?? win).location.assign(url);
  },
};

/** Open a GitHub page in the top window. */
export function openTop(url: string): void {
  topNav.go(url);
}
