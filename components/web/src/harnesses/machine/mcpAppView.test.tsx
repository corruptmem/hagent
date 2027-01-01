/**
 * TASK-210.5: the host side of an MCP Apps view.
 *
 * The view frame loads the sandbox proxy page from the sandbox origin of
 * the agent, never from the UI origin. The host talks only to that frame
 * and only to that origin. It gives the HTML to the proxy, answers
 * `ui/initialize`, sends the tool input and result, forwards `tools/call`
 * of the view to the app, and refuses other requests. Each API request
 * of the UI carries `X-Hagent-UI: 1`.
 *
 * TASK-317: a message names the view. A view that cannot show says why, and
 * only a few views run at the same time.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AGENT_ID, fakeApi } from "../../test/fakeApi";
import { McpAppView, START_MS } from "./McpAppView";
import { MAX_LIVE } from "./viewSlots";

const SANDBOX = "http://hagent.test:18000";
const PROXY = `${SANDBOX}/view-proxy?t=abc`;
const HTML = "<!doctype html><p>chart</p>";
const POST = `post-${"0".repeat(32)}`;
const MESSAGE = `/api/agents/${AGENT_ID}/machine/messages/${POST}`;

function api(gone?: string) {
  return fakeApi((call) => {
    if (call.path === `/api/agents/${AGENT_ID}/machine/view`)
      return {
        status: 200,
        body: { agent_id: AGENT_ID, origin: SANDBOX, proxy_url: PROXY },
      };
    if (call.path === `${MESSAGE}/view`)
      return gone
        ? {
            status: 409,
            body: { error: { code: gone, message: "no" } },
          }
        : {
            status: 200,
            body: {
              html: HTML,
              tool: "graph",
              input: { hours: 24 },
              result: { content: [{ type: "text", text: "ok" }] },
            },
          };
    if (call.path === `${MESSAGE}/view-call`)
      return {
        status: 200,
        body: { result: { content: [{ type: "text", text: "done" }] } },
      };
    return undefined;
  });
}

function show(count = 1) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      {Array.from({ length: count }, (_, i) => (
        <McpAppView
          key={i}
          agentId={AGENT_ID}
          messageId={POST}
          view={{
            port: "views",
            tool: "graph",
            uri: "ui://a/v",
            height: 300,
            sender: "Heating",
          }}
        />
      ))}
    </QueryClientProvider>,
  );
}

/** A message from the proxy frame (or from `source`, `origin`). */
function fromFrame(
  frame: HTMLIFrameElement,
  data: unknown,
  origin = SANDBOX,
  source: MessageEventSource | null = frame.contentWindow,
) {
  act(() => {
    window.dispatchEvent(new MessageEvent("message", { data, origin, source }));
  });
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("an MCP Apps view (TASK-210.5)", () => {
  it("frames the proxy page of the sandbox origin and speaks only to it", async () => {
    api();
    show();
    const frame =
      await screen.findByTitle<HTMLIFrameElement>("View from Heating");
    expect(frame.getAttribute("src")).toBe(PROXY);
    expect(new URL(PROXY).origin).not.toBe(window.location.origin);
    expect(frame.getAttribute("sandbox")).toBe(
      "allow-scripts allow-same-origin",
    );
    expect(frame.getAttribute("referrerpolicy")).toBe("no-referrer");
    const win = frame.contentWindow;
    if (!win) throw new Error("no frame window");
    const post = vi
      .spyOn(win, "postMessage")
      .mockImplementation(() => undefined);

    // A message from another origin or another window: no answer.
    const ready = {
      jsonrpc: "2.0",
      method: "ui/notifications/sandbox-proxy-ready",
      params: {},
    };
    fromFrame(frame, ready, window.location.origin);
    fromFrame(frame, ready, SANDBOX, window);
    expect(post).not.toHaveBeenCalled();

    // The proxy is ready: the host gives the HTML, to the sandbox origin.
    fromFrame(frame, ready);
    expect(post).toHaveBeenLastCalledWith(
      {
        jsonrpc: "2.0",
        method: "ui/notifications/sandbox-resource-ready",
        params: { html: HTML },
      },
      SANDBOX,
    );

    // ui/initialize, then the tool input and result.
    fromFrame(frame, {
      jsonrpc: "2.0",
      id: 1,
      method: "ui/initialize",
      params: { protocolVersion: "2026-01-26" },
    });
    expect(post.mock.lastCall?.[0]).toMatchObject({
      id: 1,
      result: { hostInfo: { name: "hagent" } },
    });
    fromFrame(frame, {
      jsonrpc: "2.0",
      method: "ui/notifications/initialized",
    });
    const sent = post.mock.calls.map(
      (c) => (c[0] as { method?: string }).method,
    );
    expect(sent).toContain("ui/notifications/tool-input");
    expect(sent).toContain("ui/notifications/tool-result");

    // A request that the host does not support: an error, no API call.
    fromFrame(frame, {
      jsonrpc: "2.0",
      id: 2,
      method: "ui/open-link",
      params: { url: "https://example.test" },
    });
    expect(post.mock.lastCall?.[0]).toMatchObject({
      id: 2,
      error: { code: -32601 },
    });

    // tools/call goes to the app, and the answer back to the view.
    fromFrame(frame, {
      jsonrpc: "2.0",
      id: 3,
      method: "tools/call",
      params: { name: "refresh", arguments: {} },
    });
    await waitFor(() => {
      expect(post.mock.lastCall?.[0]).toMatchObject({
        id: 3,
        result: { content: [{ text: "done" }] },
      });
    });

    // Each API request carries X-Hagent-UI.
    const fetchMock = vi.mocked(fetch);
    const posts = fetchMock.mock.calls.filter((c) => c[1]?.method === "POST");
    expect(posts.length).toBeGreaterThan(0);
    for (const [, init] of fetchMock.mock.calls) {
      expect((init?.headers as Record<string, string>)["X-Hagent-UI"]).toBe(
        "1",
      );
    }
  });

  it("says why a view does not show", async () => {
    api("machine_off");
    show();
    expect(await screen.findByText(/the machine of the agent/)).toBeVisible();
    expect(screen.queryByTitle("View from Heating")).toBeNull();
  });

  it("gives no view to a browser that cannot hold it", async () => {
    api();
    show();
    fromFrame(
      await screen.findByTitle<HTMLIFrameElement>("View from Heating"),
      {
        jsonrpc: "2.0",
        method: "ui/notifications/sandbox-unsafe",
        params: {},
      },
    );
    expect(screen.getByText(/This browser is too old/)).toBeVisible();
    expect(screen.queryByTitle("View from Heating")).toBeNull();
  });

  it("ends a view that does not start, and tries it again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    api();
    show();
    const frame =
      await screen.findByTitle<HTMLIFrameElement>("View from Heating");
    fromFrame(frame, {
      jsonrpc: "2.0",
      method: "ui/notifications/sandbox-proxy-ready",
      params: {},
    });
    act(() => {
      vi.advanceTimersByTime(START_MS);
    });
    expect(screen.getByText(/its page did not start/)).toBeVisible();
    expect(screen.queryByTitle("View from Heating")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    const second =
      await screen.findByTitle<HTMLIFrameElement>("View from Heating");
    fromFrame(second, {
      jsonrpc: "2.0",
      method: "ui/notifications/initialized",
    });
    act(() => {
      vi.advanceTimersByTime(START_MS);
    });
    expect(screen.getByTitle("View from Heating")).toBe(second);
  });

  it("never runs more than a few views, also while one closes", async () => {
    let peak = 0;
    const count = () => {
      peak = Math.max(peak, document.querySelectorAll("iframe").length);
    };
    const observer = new MutationObserver(count);
    observer.observe(document.body, { childList: true, subtree: true });
    api();
    show(MAX_LIVE + 1);
    await waitFor(() => {
      expect(screen.getAllByTitle("View from Heating")).toHaveLength(MAX_LIVE);
    });
    const before = screen.getAllByTitle("View from Heating");
    fireEvent.click(screen.getByRole("button", { name: "Show this view" }));
    // The oldest view goes, and it then waits for a press.
    await screen.findByRole("button", { name: "Show this view" });
    await waitFor(() => {
      const now = screen.getAllByTitle("View from Heating");
      expect(now).toHaveLength(MAX_LIVE);
      expect(now.filter((f) => !before.includes(f))).toHaveLength(1);
    });
    observer.disconnect();
    expect(peak).toBe(MAX_LIVE);
  });
});
