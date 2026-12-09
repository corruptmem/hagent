/**
 * An MCP Apps view of a machine agent (TASK-210.5, design-machine
 * section 9).
 *
 * The view runs in a double frame. The outer frame is the sandbox proxy
 * page on the sandbox origin of the agent (another port, so another
 * origin than the UI). The proxy puts the HTML of the view into an inner
 * frame with an opaque origin and a policy that allows no network
 * request. So the view cannot read the UI, its storage or its API.
 *
 * This component is the host side of MCP Apps: it gives the HTML to the
 * proxy, answers `ui/initialize`, sends the tool input and result, and
 * forwards `tools/call` and `resources/read` of the view to the `mcp`
 * port of the agent through the app (which records each request). It
 * refuses every other request of the view.
 */
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { request } from "../../api/client";
import { StatusChip } from "../../components/ui";
import { viewHtml } from "./runItems";

/** The MCP Apps protocol version that the host speaks. */
const PROTOCOL = "2026-01-26";
/** The largest height of a view (px). */
const MAX_HEIGHT = 2000;

interface ViewOrigin {
  agent_id: string;
  origin: string;
  proxy_url: string;
}

interface JsonRpc {
  jsonrpc: "2.0";
  id?: number | string;
  method?: string;
  params?: Record<string, unknown>;
  result?: unknown;
  error?: { code: number; message: string };
}

/** The view methods that the host forwards to the agent. */
const FORWARDED = new Set(["tools/call", "resources/read"]);

function mcp(agentId: string, method: string, params: unknown) {
  return request<{ result: unknown }>(
    "POST",
    `api/agents/${encodeURIComponent(agentId)}/machine/mcp`,
    { method, params },
  ).then((r) => r.result);
}

export interface McpAppViewProps {
  agentId: string;
  uri: string;
  /** The tool input of the view, from the run. */
  toolInput?: unknown;
  /** The tool result of the view (an MCP CallToolResult), from the run. */
  toolResult?: unknown;
}

export function McpAppView({
  agentId,
  uri,
  toolInput,
  toolResult,
}: McpAppViewProps) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [height, setHeight] = useState(160);
  const origin = useQuery({
    queryKey: ["machine", agentId, "view-origin"],
    queryFn: () =>
      request<ViewOrigin>(
        "GET",
        `api/agents/${encodeURIComponent(agentId)}/machine/view`,
      ),
    staleTime: 30 * 60_000,
  });
  const html = useQuery({
    queryKey: ["machine", agentId, "view-html", uri],
    queryFn: () => mcp(agentId, "resources/read", { uri }).then(viewHtml),
    staleTime: Infinity,
  });
  const target = origin.data?.origin;
  const page = html.data;

  useEffect(() => {
    if (!target || page == null) return;
    const post = (message: JsonRpc) => {
      frame.current?.contentWindow?.postMessage(message, target);
    };
    const reply = (id: number | string, result: unknown) => {
      post({ jsonrpc: "2.0", id, result });
    };
    const fail = (id: number | string, message: string, code = -32000) => {
      post({ jsonrpc: "2.0", id, error: { code, message } });
    };
    const onMessage = (event: MessageEvent) => {
      // Only the proxy frame of this view, from the sandbox origin.
      if (event.source !== frame.current?.contentWindow) return;
      if (event.origin !== target) return;
      const data = event.data as JsonRpc | null;
      if (data?.jsonrpc !== "2.0" || typeof data.method !== "string") return;
      const { id, method, params } = data;
      if (method === "ui/notifications/sandbox-proxy-ready") {
        post({
          jsonrpc: "2.0",
          method: "ui/notifications/sandbox-resource-ready",
          params: { html: page },
        });
        return;
      }
      if (method === "ui/notifications/initialized") {
        post({
          jsonrpc: "2.0",
          method: "ui/notifications/tool-input",
          params: { arguments: toolInput ?? {} },
        });
        if (toolResult !== undefined && toolResult !== null) {
          post({
            jsonrpc: "2.0",
            method: "ui/notifications/tool-result",
            params: toolResult as Record<string, unknown>,
          });
        }
        return;
      }
      if (method === "ui/notifications/size-changed") {
        const h = Number(params?.height);
        if (h > 0) setHeight(Math.min(Math.ceil(h), MAX_HEIGHT));
        return;
      }
      if (id === undefined) return;
      if (method === "ui/initialize") {
        reply(id, {
          protocolVersion: PROTOCOL,
          hostInfo: { name: "hagent", version: "1" },
          hostCapabilities: { serverTools: {}, serverResources: {} },
          hostContext: { displayMode: "inline", platform: "web" },
        });
        return;
      }
      if (method === "ping") {
        reply(id, {});
        return;
      }
      if (FORWARDED.has(method)) {
        mcp(agentId, method, params ?? {}).then(
          (result) => {
            reply(id, result);
          },
          (err: unknown) => {
            fail(id, err instanceof Error ? err.message : "the call failed");
          },
        );
        return;
      }
      fail(id, `the host does not support ${method}`, -32601);
    };
    window.addEventListener("message", onMessage);
    return () => {
      window.removeEventListener("message", onMessage);
    };
  }, [agentId, target, page, toolInput, toolResult]);

  if (origin.isError || html.isError) {
    return (
      <div className="agui-view-card" role="note">
        <StatusChip tone="error">View unavailable</StatusChip>{" "}
        <code>{uri}</code>
      </div>
    );
  }
  if (!origin.data || page === undefined) {
    return (
      <div className="agui-view-card" role="note">
        <span className="muted">Loading the view </span>
        <code>{uri}</code>
      </div>
    );
  }
  if (page === null) {
    return (
      <div className="agui-view-card" role="note">
        <span className="muted">The view has no HTML </span>
        <code>{uri}</code>
      </div>
    );
  }
  return (
    <iframe
      ref={frame}
      className="agui-view-frame"
      title={`View ${uri}`}
      src={origin.data.proxy_url}
      // The proxy page needs its own origin (MCP Apps); it is another
      // origin than the UI, so it cannot read the UI.
      sandbox="allow-scripts allow-same-origin"
      referrerPolicy="no-referrer"
      style={{ height: `${String(height)}px` }}
    />
  );
}
