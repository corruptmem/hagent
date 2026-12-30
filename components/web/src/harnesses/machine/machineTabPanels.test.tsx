/**
 * TASK-231.10: the machine agent screen has no tab strip. The /versions
 * panel holds the content of the old Code tab, and the /report panel the
 * content of the old Report tab. The old addresses of the tabs open the
 * panels.
 */
import { screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { logApi, logId, makeLog } from "../../test/invocationLog";
import { renderApp } from "../../test/render";

const BASE = `/api/agents/${AGENT_ID}`;

function app() {
  const agent = makeAgent();
  const log = logApi({ rows: makeLog(3) });
  const found: Record<string, unknown> = {
    [BASE]: {
      ...agent,
      definition: { ...agent.definition, kind: "machine" },
    },
    [`${BASE}/machine/chat`]: {
      agent_id: AGENT_ID,
      next_cursor: null,
      entries: [],
    },
    [`${BASE}/machine/requests`]: { requests: [] },
    [`${BASE}/machine/problems`]: { problems: [], waiting: 0 },
    [`${BASE}/machine/options`]: { options: [], version: 0 },
    [`${BASE}/machine/inbox`]: { items: [] },
    [`${BASE}/machine/turns`]: { turns: [] },
    [`${BASE}/machine/states`]: { items: [] },
    [`${BASE}/machine/versions`]: {
      versions: [],
      disk_used_bytes: 0,
      disk_cap_bytes: 1_000_000_000,
      disk_kept_bytes: 0,
      cap_full: false,
      broken_mounted: null,
    },
    [`${BASE}/pins`]: { agent_id: AGENT_ID, pins: [] },
  };
  return fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    if (call.method === "GET" && path in found)
      return { status: 200, body: found[path] };
    return log(call);
  });
}

/** A window of 1000 px or wider shows the panel next to the chat. */
function wide() {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === "(min-width: 1000px)",
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    addListener: () => undefined,
    removeListener: () => undefined,
  }));
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the machine agent screen with no tabs (TASK-231.10)", () => {
  it("has no tab strip, but keeps the agent drop-down", async () => {
    app();
    renderApp(`/agents/${AGENT_ID}/chat`);
    expect(
      await screen.findByRole("textbox", { name: "Message" }),
    ).toBeVisible();
    expect(
      await screen.findByRole("button", { name: /Test agent/ }),
    ).toBeVisible();
    expect(screen.queryByRole("navigation", { name: "Agent" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Code" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Report" })).toBeNull();
  });

  it("opens /versions from the old Code tab address", async () => {
    wide();
    app();
    const { router } = renderApp(`/agents/${AGENT_ID}/code`);
    const panel = await screen.findByRole("complementary", {
      name: "Versions",
    });
    expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
    expect(router.state.location.search).toEqual({ view: "versions" });
    expect(
      within(panel).queryByRole("heading", { name: "Chat model" }),
    ).toBeNull();
    expect(await within(panel).findByText("No versions yet.")).toBeVisible();
  });

  it("opens /versions from the versions address", async () => {
    app();
    const { router } = renderApp(`/agents/${AGENT_ID}/versions`);
    await waitFor(() => {
      expect(router.state.location.search).toEqual({ view: "versions" });
    });
    expect(router.state.location.pathname).toBe(`/agents/${AGENT_ID}/chat`);
  });

  it("opens /report from the old Report tab address", async () => {
    wide();
    app();
    const { router } = renderApp(`/agents/${AGENT_ID}/report`);
    const panel = await screen.findByRole("complementary", { name: "Report" });
    expect(router.state.location.search).toEqual({ view: "report" });
    expect(
      await within(panel).findByRole("heading", { name: "Cost by day" }),
    ).toBeVisible();
    // TASK-293.12: the comparison with the provider, closed.
    expect(within(panel).getByText("Provider spend by day")).toBeVisible();
    expect(
      await within(panel).findByRole("heading", { name: "Machine" }),
    ).toBeVisible();
    expect(within(panel).getByRole("heading", { name: "Runs" })).toBeVisible();
  });

  it("opens a run of /report on the trace page, not in the chat", async () => {
    wide();
    app();
    renderApp(`/agents/${AGENT_ID}/chat?view=report`);
    const panel = await screen.findByRole("complementary", { name: "Report" });
    await waitFor(() => {
      expect(
        panel.querySelector(`[data-invocation="${logId(1)}"] a.activity-time`),
      ).not.toBeNull();
    });
    const link = panel.querySelector(
      `[data-invocation="${logId(1)}"] a.activity-time`,
    );
    expect(link?.getAttribute("href")).toBe(
      `/agents/${AGENT_ID}/invocations/${logId(1)}`,
    );
  });

  it("opens the trace of an old Report address on the trace page", async () => {
    app();
    const { router } = renderApp(
      `/agents/${AGENT_ID}/report?trace=${logId(2)}`,
    );
    await waitFor(() => {
      expect(router.state.location.pathname).toBe(
        `/agents/${AGENT_ID}/invocations/${logId(2)}`,
      );
    });
  });
});
