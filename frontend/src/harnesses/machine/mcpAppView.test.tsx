/**
 * TASK-210.5: the host side of an MCP Apps view.
 *
 * The view frame loads the sandbox proxy page from the sandbox origin of
 * the agent, never from the UI origin. The host talks only to that frame
 * and only to that origin. It gives the HTML to the proxy, answers
 * `ui/initialize`, sends the tool input and result, forwards `tools/call`
 * of the view to the app, and refuses other requests. Each API request
 * of the UI carries `X-Hagent-UI: 1`.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AGENT_ID, fakeApi } from "../../test/fakeApi";
import { McpAppView } from "./McpAppView";
import { viewHtml } from "./runItems";

const SANDBOX = "http://hagent.test:18000";
const PROXY = `${SANDBOX}/view-proxy?t=abc`;
const HTML = "<!doctype html><p>chart</p>";

function api() {
  return fakeApi((call) => {
    if (call.path === `/api/agents/${AGENT_ID}/machine/view`)
      return {
        status: 200,
        body: { agent_id: AGENT_ID, origin: SANDBOX, proxy_url: PROXY },
      };
    if (call.path === `/api/agents/${AGENT_ID}/machine/mcp`) {
      const body = call.body as { method: string; params: unknown };
      if (body.method === "resources/read")
        return {
          status: 200,
          body: { result: { contents: [{ uri: "ui://a/v", text: HTML }] } },
        };
      return {
        status: 200,
        body: { result: { content: [{ type: "text", text: "done" }] } },
      };
    }
    return undefined;
  });
}

function show() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <McpAppView
        agentId={AGENT_ID}
        uri="ui://a/v"
        toolInput={{ hours: 24 }}
        toolResult={{ content: [{ type: "text", text: "ok" }] }}
      />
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
  vi.unstubAllGlobals();
});

describe("an MCP Apps view (TASK-210.5)", () => {
  it("reads the HTML of a resources/read result", () => {
    expect(viewHtml({ contents: [{ text: "<p>a</p>" }] })).toBe("<p>a</p>");
    expect(viewHtml({ contents: [{ blob: btoa("<p>b</p>") }] })).toBe(
      "<p>b</p>",
    );
    expect(viewHtml({ contents: [] })).toBeNull();
    expect(viewHtml(null)).toBeNull();
  });

  it("frames the proxy page of the sandbox origin and speaks only to it", async () => {
    api();
    show();
    const frame = await screen.findByTitle<HTMLIFrameElement>("View ui://a/v");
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

  it("shows a note when the view is unavailable", async () => {
    fakeApi(() => ({ status: 503, body: { error: { code: "x" } } }));
    show();
    expect(await screen.findByText("View unavailable")).toBeInTheDocument();
  });
});
