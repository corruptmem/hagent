import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import { StrictMode } from "react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  finishReturn,
  parseReturn,
  pendingReturn,
  returnAddress,
  routeReturn,
  takeReturn,
  topNav,
  type GitHubState,
} from "../../api/github";
import { fakeApi, GITHUB_OFF, type Call } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { GitHub } from "./general/GitHub";
import { settingsBody } from "../../test/settings";

// The GitHub connection (TASK-66.11.1): the Settings › GitHub page, the
// return of GitHub, and the return address on a standalone install and
// behind HA Ingress.

const CONNECTED: GitHubState = {
  connected: true,
  slug: "hagent-abc123",
  owner: "example-owner",
  installed: true,
  manage_url: "https://github.com/apps/hagent-abc123/installations/new",
  app_url: "https://github.com/apps/hagent-abc123",
};

/** A fake window: an address and a history. `top` is another fake window
 * (the HA page of the Ingress frame) or the window itself. */
function fakeWindow(href: string, top?: Window): Window {
  const win: { location: URL; history: unknown; top?: unknown } = {
    location: new URL(href),
    history: {
      state: null,
      replaceState: vi.fn((_state: unknown, _title: string, url: string) => {
        win.location = new URL(url, win.location.href);
      }),
    },
  };
  win.top = top ?? win;
  return win as unknown as Window;
}

type Reply = { status: number; body: unknown } | undefined;

/** The fake API with the settings of the Settings screen. */
function api(handler: (call: Call) => Reply) {
  const settings = settingsBody({});
  return fakeApi((call) =>
    call.method === "GET" && call.path === "/api/settings"
      ? { status: 200, body: settings }
      : handler(call),
  );
}

afterEach(() => {
  finishReturn();
});

describe("the return of GitHub", () => {
  it("reads the code of the manifest flow and the installation", () => {
    expect(parseReturn("?code=abc&state=s1")).toEqual({
      kind: "created",
      code: "abc",
      state: "s1",
    });
    expect(
      parseReturn("?installation_id=42&setup_action=install&state=s2"),
    ).toEqual({ kind: "installed", installationId: "42", state: "s2" });
    // GitHub may not pass the state on to the setup URL.
    expect(parseReturn("?installation_id=42")).toEqual({
      kind: "installed",
      installationId: "42",
      state: null,
    });
    expect(parseReturn("?code=abc")).toBeNull();
    expect(parseReturn("?installation_id=4x2")).toBeNull();
    expect(parseReturn("")).toBeNull();
  });

  it("finds the return in the address of the UI (standalone)", () => {
    const win = fakeWindow("https://hagent.example/?code=abc&state=s1");
    expect(routeReturn(win, "")).toBe(true);
    expect(pendingReturn()).toEqual({
      kind: "created",
      code: "abc",
      state: "s1",
    });
    // The used state leaves the address.
    expect(win.location.href).toBe(
      "https://hagent.example/settings/general/github",
    );
  });

  it("finds the return in the HA page around the Ingress frame", () => {
    const top = fakeWindow(
      "https://ha.example/hassio/ingress/local_hagent?code=abc&state=s1&x=1",
    );
    const frame = fakeWindow("https://ha.example/api/hassio_ingress/tok/", top);
    expect(takeReturn(frame)).toBe(true);
    expect(pendingReturn()?.kind).toBe("created");
    // The HA address keeps its other query keys.
    expect(top.location.href).toBe(
      "https://ha.example/hassio/ingress/local_hagent?x=1",
    );
  });

  it("finds no return in a plain address", () => {
    const win = fakeWindow("https://hagent.example/agents");
    expect(routeReturn(win, "")).toBe(false);
    expect(pendingReturn()).toBeNull();
    expect(win.location.href).toBe("https://hagent.example/agents");
  });

  it("names the top page as the return address", () => {
    const top = fakeWindow("https://ha.example/hassio/ingress/local_hagent");
    const frame = fakeWindow(
      "https://ha.example/api/hassio_ingress/tok/agents",
      top,
    );
    expect(returnAddress(frame)).toBe(
      "https://ha.example/hassio/ingress/local_hagent",
    );
    // Standalone: the origin and the base path of the UI (here "").
    expect(returnAddress(fakeWindow("https://hagent.example/agents/x"))).toBe(
      "https://hagent.example/",
    );
  });
});

describe("Settings › GitHub", () => {
  // The calls of this block go through `api`.
  it("connects through the manifest form in the top window", async () => {
    const submit = vi
      .spyOn(HTMLFormElement.prototype, "submit")
      .mockImplementation(() => undefined);
    const { calls } = api((call) =>
      call.method === "POST" && call.path === "/api/github/connect"
        ? {
            status: 200,
            body: {
              action: "https://github.com/settings/apps/new?state=s1",
              manifest: '{"name":"hagent-x"}',
            },
          }
        : undefined,
    );
    renderApp("/settings/general/github");
    const form = await screen.findByRole("form", { name: "Connect GitHub" });
    expect(within(form).getByText("Not connected")).toBeInTheDocument();
    await userEvent.type(
      within(form).getByLabelText("Organization (optional)"),
      "example-org",
    );
    await userEvent.click(
      within(form).getByRole("button", { name: "Connect GitHub" }),
    );
    await waitFor(() => {
      expect(submit).toHaveBeenCalled();
    });
    const body = calls.find((c) => c.path === "/api/github/connect")?.body;
    expect(body).toEqual({
      return_url: `${window.location.origin}/`,
      organization: "example-org",
    });
    // The form that the app submitted: the `this` of the call.
    const sent = submit.mock.contexts[0] as HTMLFormElement;
    expect(sent.action).toBe("https://github.com/settings/apps/new?state=s1");
    expect(sent.method).toBe("post");
    expect(sent.target).toBe("_top");
    const field = sent.querySelector<HTMLInputElement>(
      'input[name="manifest"]',
    );
    expect(field?.value).toBe('{"name":"hagent-x"}');
    submit.mockRestore();
  });

  it("finishes the create step and offers the install", async () => {
    takeReturn(fakeWindow("https://hagent.example/?code=abc&state=s1"));
    const assign = vi.spyOn(topNav, "go").mockImplementation(() => undefined);
    const { calls } = api((call) =>
      call.method === "POST" && call.path === "/api/github/created"
        ? {
            status: 200,
            body: {
              install_url:
                "https://github.com/apps/hagent-abc123/installations/new?state=s2",
              github: { ...CONNECTED, installed: false },
            },
          }
        : undefined,
    );
    renderApp("/settings/general/github");
    const install = await screen.findAllByRole("button", {
      name: "Install on GitHub",
    });
    expect(
      calls.filter((c) => c.path === "/api/github/created").map((c) => c.body),
    ).toEqual([{ code: "abc", state: "s1" }]);
    expect(pendingReturn()).toBeNull();
    const first = install[0];
    if (!first) throw new Error("no button");
    await userEvent.click(first);
    expect(assign).toHaveBeenCalledWith(
      "https://github.com/apps/hagent-abc123/installations/new?state=s2",
    );
    vi.restoreAllMocks();
  });

  it("posts a return one time in React StrictMode", async () => {
    takeReturn(fakeWindow("https://hagent.example/?installation_id=42"));
    const { calls } = api((call) =>
      call.method === "POST" && call.path === "/api/github/installed"
        ? { status: 200, body: CONNECTED }
        : undefined,
    );
    const client = new QueryClient();
    render(
      <StrictMode>
        <QueryClientProvider client={client}>
          <GitHub />
        </QueryClientProvider>
      </StrictMode>,
    );
    expect(await screen.findByText("The App is installed.")).toBeVisible();
    expect(
      calls.filter((c) => c.path === "/api/github/installed"),
    ).toHaveLength(1);
  });

  it("finishes the install step", async () => {
    takeReturn(fakeWindow("https://hagent.example/?installation_id=42"));
    const { calls } = api((call) =>
      call.method === "POST" && call.path === "/api/github/installed"
        ? { status: 200, body: CONNECTED }
        : undefined,
    );
    renderApp("/settings/general/github");
    expect(await screen.findByText("The App is installed.")).toBeVisible();
    expect(calls.find((c) => c.path === "/api/github/installed")?.body).toEqual(
      { installation_id: "42", state: null },
    );
  });

  it("shows a failed return step", async () => {
    takeReturn(fakeWindow("https://hagent.example/?code=abc&state=old"));
    api((call) =>
      call.method === "POST" && call.path === "/api/github/created"
        ? {
            status: 400,
            body: {
              error: {
                code: "bad_state",
                message:
                  "the state of the GitHub return is wrong, used or expired",
              },
            },
          }
        : undefined,
    );
    renderApp("/settings/general/github");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "wrong, used or expired",
    );
  });

  it("shows the connection and disconnects", async () => {
    let state = CONNECTED;
    const { calls } = api((call) => {
      if (call.path !== "/api/github") return undefined;
      if (call.method === "DELETE") state = GITHUB_OFF;
      return { status: 200, body: state };
    });
    renderApp("/settings/general/github");
    expect(await screen.findByText("Connected")).toBeVisible();
    expect(screen.getByText("hagent-abc123")).toBeVisible();
    const manage = screen.getByRole("link", { name: "Manage on GitHub" });
    expect(manage).toHaveAttribute("href", CONNECTED.manage_url);
    expect(manage).toHaveAttribute("target", "_blank");
    await userEvent.click(screen.getByRole("button", { name: "Disconnect" }));
    const dialog = screen.getByRole("dialog", { name: "Disconnect GitHub" });
    expect(dialog).toHaveTextContent("The App stays on GitHub");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Disconnect" }),
    );
    expect(
      await screen.findByRole("form", { name: "Connect GitHub" }),
    ).toBeVisible();
    expect(calls.some((c) => c.method === "DELETE")).toBe(true);
  });

  it("offers the install when the App is not installed", async () => {
    api((call) =>
      call.path === "/api/github" && call.method === "GET"
        ? { status: 200, body: { ...CONNECTED, installed: false } }
        : undefined,
    );
    renderApp("/settings/general/github");
    expect(await screen.findByText("Not installed")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Install on GitHub" }),
    ).toBeVisible();
    expect(screen.queryByRole("link", { name: "Manage on GitHub" })).toBeNull();
  });
});
