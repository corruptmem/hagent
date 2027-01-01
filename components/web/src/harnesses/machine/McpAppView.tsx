/**
 * The MCP Apps view of a chat message (TASK-210.5, TASK-317, design-machine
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
 * port of the agent through the app (which checks and records each request).
 * It refuses every other request of the view: a view cannot write in the chat
 * and cannot open a link.
 *
 * The message fixes the height, so the chat does not move when a view loads.
 */
import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useSyncExternalStore } from "react";
import { ApiError, request } from "../../api/client";
import type { ChatView } from "../../api/machineChat";
import { Icon } from "../../components/ui";
import { VIEW_TEXT } from "../../help";
import { hostContext } from "./mcpView";
import {
  closed,
  fail as failSlot,
  forget,
  reasonOf,
  seen,
  show,
  stateOf,
  subscribe,
} from "./viewSlots";

/** The MCP Apps protocol version that the host speaks. */
const PROTOCOL = "2026-01-26";
/** A view loads a little before it comes into sight. */
const NEAR = "200px 0px";
/** The app gives the page in this time: the server of the agent has 60 seconds. */
const LOAD_MS = 70_000;
/** A page tells in this time that it started (`ui/notifications/initialized`). */
export const START_MS = 15_000;

interface ViewOrigin {
  agent_id: string;
  origin: string;
  proxy_url: string;
}

interface ViewPage {
  html: string;
  tool: string | null;
  input: Record<string, unknown>;
  result: Record<string, unknown> | null;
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

export interface McpAppViewProps {
  agentId: string;
  messageId: string;
  view: ChatView;
}

export function McpAppView({ agentId, messageId, view }: McpAppViewProps) {
  const id = useId();
  const box = useRef<HTMLElement>(null);
  const state = useSyncExternalStore(subscribe, () => stateOf(id));
  const reason = reasonOf(id);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const done = () => {
      forget(id);
    };
    if (typeof IntersectionObserver === "undefined") {
      seen(id, el, true);
      return done;
    }
    const observer = new IntersectionObserver(
      (found) => {
        seen(id, el, found.at(-1)?.isIntersecting === true);
      },
      { rootMargin: NEAR },
    );
    observer.observe(el);
    return () => {
      observer.disconnect();
      done();
    };
  }, [id]);
  return (
    <figure
      ref={box}
      className="chat-view"
      aria-label={`View from ${view.sender}`}
    >
      <figcaption className="chat-view-head">
        <Icon name="nodes" size={14} />
        <span>
          View from <bdi>{view.sender}</bdi>
        </span>
      </figcaption>
      {state === "live" || state === "closing" ? (
        <ViewFrame
          agentId={agentId}
          messageId={messageId}
          view={view}
          slot={id}
          closing={state === "closing"}
        />
      ) : state === "failed" ? (
        <div className="chat-view-note" role="note">
          <span>{VIEW_TEXT[reason] ?? VIEW_TEXT.other}</span>
          {/* The same browser gives the same answer. */}
          {reason === "unsafe" ? null : (
            <button
              type="button"
              onClick={() => {
                show(id);
              }}
            >
              Try again
            </button>
          )}
        </div>
      ) : (
        <div
          className="chat-view-body"
          style={{ height: heightOf(view.height) }}
        >
          {state === "waiting" ? (
            <button
              type="button"
              onClick={() => {
                show(id);
              }}
            >
              Show this view
            </button>
          ) : state === "queued" ? (
            <span className="muted">Loading the view…</span>
          ) : null}
        </div>
      )}
    </figure>
  );
}

function heightOf(height: number): string {
  return `min(${String(height)}px, 70svh)`;
}

function ViewFrame({
  agentId,
  messageId,
  view,
  slot,
  closing,
}: McpAppViewProps & { slot: string; closing: boolean }) {
  const frame = useRef<HTMLIFrameElement>(null);
  const agent = `api/agents/${encodeURIComponent(agentId)}/machine`;
  const message = `${agent}/messages/${encodeURIComponent(messageId)}`;
  // A new answer would load the frame again and lose the state of the view.
  // So each frame reads one time. The token of the address is valid for an hour.
  const once = {
    staleTime: Infinity,
    gcTime: 0,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  } as const;
  const origin = useQuery({
    queryKey: ["machine-view", agentId, messageId, "origin"],
    queryFn: () => request<ViewOrigin>("GET", `${agent}/view`),
    ...once,
  });
  const page = useQuery({
    queryKey: ["machine-view", agentId, messageId, "page"],
    queryFn: () => request<ViewPage>("GET", `${message}/view`),
    ...once,
  });
  const target = origin.data?.origin;
  const data = page.data;
  const loaded = target !== undefined && data !== undefined;
  const error = page.error ?? origin.error;
  // The proxy page answered. Without it, the browser cannot reach the sandbox port.
  const proxy = useRef(false);
  const started = useRef(false);

  useEffect(() => {
    if (!error) return;
    failSlot(slot, error instanceof ApiError ? error.code : "other");
  }, [slot, error]);

  // A frame with no answer must not stay empty and keep its place.
  useEffect(() => {
    const late = setTimeout(
      () => {
        if (started.current) return;
        if (!loaded) failSlot(slot, "no_answer");
        else failSlot(slot, proxy.current ? "no_start" : "no_frame");
      },
      loaded ? START_MS : LOAD_MS,
    );
    return () => {
      clearTimeout(late);
    };
  }, [slot, loaded]);

  useEffect(() => {
    if (!target || !data) return;
    const post = (sent: JsonRpc) => {
      frame.current?.contentWindow?.postMessage(sent, target);
    };
    const notify = (method: string, params: Record<string, unknown>) => {
      post({ jsonrpc: "2.0", method: `ui/notifications/${method}`, params });
    };
    const reply = (id: number | string, result: unknown) => {
      post({ jsonrpc: "2.0", id, result });
    };
    const fail = (id: number | string, text: string, code = -32000) => {
      post({ jsonrpc: "2.0", id, error: { code, message: text } });
    };
    const onMessage = (event: MessageEvent) => {
      // Only the proxy frame of this view, from the sandbox origin.
      if (event.source !== frame.current?.contentWindow) return;
      if (event.origin !== target) return;
      const got = event.data as JsonRpc | null;
      if (got?.jsonrpc !== "2.0" || typeof got.method !== "string") return;
      const { id, method, params } = got;
      if (method === "ui/notifications/sandbox-unsafe") {
        failSlot(slot, "unsafe");
        return;
      }
      if (method === "ui/notifications/sandbox-proxy-ready") {
        proxy.current = true;
        notify("sandbox-resource-ready", { html: data.html });
        return;
      }
      if (method === "ui/notifications/initialized") {
        if (started.current) return;
        started.current = true;
        notify("tool-input", { arguments: data.input });
        if (data.result) notify("tool-result", data.result);
        return;
      }
      if (id === undefined) return;
      if (method === "ui/initialize") {
        reply(id, {
          protocolVersion: PROTOCOL,
          hostInfo: { name: "hagent", version: "1" },
          hostCapabilities: { serverTools: {}, serverResources: {} },
          hostContext: hostContext(frame.current),
        });
        return;
      }
      if (method === "ping") {
        reply(id, {});
        return;
      }
      if (FORWARDED.has(method)) {
        request<{ result: unknown }>("POST", `${message}/view-call`, {
          method,
          params: params ?? {},
        }).then(
          (r) => {
            reply(id, r.result);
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
    // The person changed the theme.
    const scheme = new MutationObserver(() => {
      if (started.current)
        notify("host-context-changed", hostContext(frame.current));
    });
    scheme.observe(document.documentElement, {
      attributeFilter: ["data-scheme"],
    });
    return () => {
      window.removeEventListener("message", onMessage);
      scheme.disconnect();
    };
  }, [target, data, message, slot]);

  useEffect(() => {
    if (!closing) return;
    const win = frame.current?.contentWindow;
    if (!win || !target) {
      closed(slot);
      return;
    }
    const id = "hagent-teardown";
    const onAnswer = (event: MessageEvent) => {
      if (event.source === win && (event.data as JsonRpc | null)?.id === id)
        closed(slot);
    };
    window.addEventListener("message", onAnswer);
    const params = { reason: "The view is out of sight" };
    win.postMessage(
      { jsonrpc: "2.0", id, method: "ui/resource-teardown", params },
      target,
    );
    return () => {
      window.removeEventListener("message", onAnswer);
    };
  }, [closing, target, slot]);

  if (!origin.data || !data)
    return (
      <div className="chat-view-body" style={{ height: heightOf(view.height) }}>
        <span className="muted">Loading the view…</span>
      </div>
    );
  return (
    <iframe
      ref={frame}
      className="chat-view-frame"
      title={`View from ${view.sender}`}
      src={origin.data.proxy_url}
      // The proxy page needs its own origin (MCP Apps); it is another
      // origin than the UI, so it cannot read the UI.
      sandbox="allow-scripts allow-same-origin"
      referrerPolicy="no-referrer"
      style={{ height: heightOf(view.height) }}
    />
  );
}
