import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { request } from "./api/client";
import { useChangeEvents } from "./events";
import { navigation } from "./login";
import { fakeApi, type Handler } from "./test/fakeApi";
import { renderApp } from "./test/render";
import { settingsBody } from "./test/settings";
import { FakeWebSocket } from "./test/setup";

const REFUSED = {
  status: 401,
  body: { error: { code: "login_required", message: "sign in to hagent" } },
};

const settings: Handler = (call) =>
  call.path === "/api/settings"
    ? { status: 200, body: settingsBody({}) }
    : undefined;

describe("the login (TASK-267.1)", () => {
  const open = vi.spyOn(navigation, "open");

  beforeEach(() => {
    open.mockReset();
    // A new page view: the page can open the login again.
    window.dispatchEvent(new Event("pageshow"));
    window.history.replaceState(null, "", "/agents/a1/chat?view=status");
  });

  afterEach(() => {
    window.history.replaceState(null, "", "/");
  });

  it("opens the login page once, with the way back", async () => {
    fakeApi(() => REFUSED);
    const calls = [1, 2].map(() => request("GET", "api/agents"));
    for (const call of calls)
      await expect(call).rejects.toMatchObject({ code: "login_required" });
    expect(open.mock.calls).toEqual([
      [
        "http://localhost:3000/api/login?next=%2Fagents%2Fa1%2Fchat%3Fview%3Dstatus",
      ],
    ]);
  });

  it("stays on the page for each other error", async () => {
    for (const [status, code] of [
      [401, "unauthorized"],
      [403, "forbidden"],
      [502, "agent_error"],
    ] as const) {
      fakeApi(() => ({ status, body: { error: { code, message: "no" } } }));
      await expect(request("GET", "api/agents")).rejects.toMatchObject({
        code,
      });
    }
    expect(open).not.toHaveBeenCalled();
  });

  it("asks for the session when the event socket closes", async () => {
    fakeApi((call) => (call.path === "/api/session" ? REFUSED : undefined));
    const client = new QueryClient();
    const { unmount } = renderHook(
      () => {
        useChangeEvents();
      },
      {
        wrapper: ({ children }: { children: ReactNode }) => (
          <QueryClientProvider client={client}>{children}</QueryClientProvider>
        ),
      },
    );
    act(() => {
      FakeWebSocket.instances[0]?.onclose?.();
    });
    await waitFor(() => {
      expect(open).toHaveBeenCalledTimes(1);
    });
    unmount();
  });

  it("shows the person and signs out", async () => {
    const { calls } = fakeApi((call) => {
      if (call.path === "/api/session")
        return {
          status: 200,
          body: { login: true, person: { id: "p1", name: "Person A" } },
        };
      if (call.path === "/api/logout") return { status: 200, body: {} };
      return settings(call);
    });
    renderApp("/settings/general/account");
    await screen.findByText("Person A");
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));
    await waitFor(() => {
      expect(open).toHaveBeenCalledWith("http://localhost:3000/api/login");
    });
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(1);
  });

  it("says that the login is off", async () => {
    fakeApi(settings);
    renderApp("/settings/general/account");
    await screen.findByText("The login is off.");
    expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
  });
});
