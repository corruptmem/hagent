import { A2uiSurface, type ReactCatalogComponent } from "@a2ui/react";
import {
  MessageProcessor,
  type ActionPayload,
  type ProcessableMessage,
} from "@a2ui/web_core";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { ApiError } from "../../api/client";
import {
  machineChatApi,
  type ChatPanel,
  type PanelAction,
} from "../../api/machineChat";
import { newSendId } from "../../harnesses/machine/sendId";
import { nameText, visible } from "../plainText";
import { Icon } from "../ui";
import { createHagentCatalog, PanelRuntimeContext } from "./catalog";
import {
  validatePanelPayload,
  checkActionSize,
  parsePanelUrl,
  panelUrlHost,
} from "./safety";
import "./a2ui.css";

export interface A2uiSurfaceRuntimeProps {
  agentId: string;
  agentName: string;
  messageId: string;
  panel: ChatPanel;
  enabled: boolean;
}

type Checked = NonNullable<ReturnType<typeof validatePanelPayload>>;

function createView(checked: Checked) {
  type Handlers = {
    action: (event: ActionPayload) => void;
    url: (url: string) => void;
  };
  let events: Handlers | undefined;
  const catalog = createHagentCatalog({
    onRequestOpenUrl: (url) => {
      events?.url(url);
    },
  });
  const errors: unknown[] = [];
  const processor = new MessageProcessor<ReactCatalogComponent>(
    [catalog],
    (action) => {
      events?.action(action);
    },
    {
      version: "1.0",
      reportErrorsOnly: true,
      errorHandler: (error) => {
        errors.push(error);
      },
    },
  );
  processor.processMessages([checked.message as unknown as ProcessableMessage]);
  const surface = Array.from(processor.model.surfacesMap.values())[0];
  if (!surface || errors.length) return null;
  return {
    surface,
    listen(handlers: Handlers) {
      events = handlers;
      return () => {
        events = undefined;
      };
    },
  };
}

export function A2uiSurfaceRuntime(props: A2uiSurfaceRuntimeProps) {
  const checked = useMemo(
    () => validatePanelPayload(props.panel.a2ui),
    [props.panel.a2ui],
  );
  return checked && props.panel.format === 1 ? (
    <Panel {...props} checked={checked} />
  ) : null;
}

// The chat keys the view by agent, message and revision. Only a replacement
// resets the input values. A refresh replaces the data behind the same form.
function Panel({
  agentId,
  agentName,
  messageId,
  panel,
  enabled,
  checked,
}: A2uiSurfaceRuntimeProps & { checked: Checked }) {
  const [view] = useState(() => createView(checked));
  const [url, setUrl] = useState<string | null>(null);
  const [status, setStatus] = useState<"idle" | "sending" | "sent" | "failed">(
    "idle",
  );
  const [problem, setProblem] = useState("");
  const request = useRef<{ key: string; body: string; busy: boolean } | null>(
    null,
  );
  const version = useRef(panel.data_revision);
  const closed = panel.state === "closed";
  const sent = panel.state === "sent" || status === "sent";
  const locked =
    !enabled ||
    closed ||
    (sent && panel.mode === "once") ||
    status === "sending";

  useLayoutEffect(() => {
    if (!view || version.current === panel.data_revision) return;
    version.current = panel.data_revision;
    const model = view.surface.dataModel;
    const inputs = Array.from(checked.inputs, (path) => ({
      path,
      value: model.get(path) as unknown,
    }));
    model.set("/", checked.data, true);
    for (const { path, value } of inputs) model.set(path, value, true);
  }, [view, checked, panel.data_revision]);

  function showLink(raw: string) {
    setUrl(parsePanelUrl(raw));
  }

  useLayoutEffect(() => {
    if (!view) return;
    return view.listen({
      url: showLink,
      action: (event) => {
        if (locked || request.current?.busy) return;
        const action: PanelAction = {
          name: event.name,
          surfaceId: event.surfaceId,
          sourceComponentId: event.sourceComponentId,
          context: event.context,
        };
        if (!checkActionSize(action).ok) {
          setProblem("This action is too large to send.");
          setStatus("failed");
          return;
        }
        const body = JSON.stringify(action);
        const previous = request.current;
        const key = previous?.body === body ? previous.key : newSendId();
        const attempt = { key, body, busy: true };
        request.current = attempt;
        setStatus("sending");
        const timeout = setTimeout(() => {
          if (request.current !== attempt) return;
          attempt.busy = false;
          setStatus("failed");
          setProblem("No reply from hagent. Try again.");
        }, 15000);
        void machineChatApi
          .panelAction(agentId, messageId, {
            revision: panel.revision,
            key,
            action,
          })
          .then(() => {
            if (request.current !== attempt) return;
            request.current = null;
            setStatus("sent");
          })
          .catch((error: unknown) => {
            if (request.current !== attempt) return;
            attempt.busy = false;
            setStatus("failed");
            setProblem(
              error instanceof ApiError && error.code === "conflict"
                ? "This panel changed or closed. Check the latest message."
                : "Could not send. Try again.",
            );
          })
          .finally(() => {
            clearTimeout(timeout);
          });
      },
    });
  }, [view, locked, agentId, messageId, panel.revision]);

  if (!view) return null;
  const sender = nameText(agentName);
  const host = url ? panelUrlHost(url) : null;
  return (
    <figure className="a2ui-frame" aria-label={"Panel from " + sender}>
      <figcaption className="a2ui-frame-head">
        <Icon name="nodes" size={14} />
        <span>
          Panel from <bdi>{sender}</bdi>
        </span>
      </figcaption>
      <div className="a2ui-panel">
        <PanelRuntimeContext
          value={{ onLink: showLink, actionBusy: locked, insideButton: false }}
        >
          <A2uiSurface surface={view.surface} />
        </PanelRuntimeContext>
        {url ? (
          <div
            className="a2ui-link-check"
            role="region"
            aria-label="Link check"
          >
            <div className="a2ui-link-check-text">
              <p className="a2ui-link-check-title">Open external link?</p>
              {host ? (
                <p className="a2ui-link-check-host">
                  Host: <code>{visible(host)}</code>
                </p>
              ) : null}
              <p className="a2ui-link-check-url">{visible(url)}</p>
            </div>
            <div className="a2ui-link-check-actions">
              <button
                type="button"
                className="primary a2ui-button"
                onClick={() => {
                  window.open(url, "_blank", "noopener,noreferrer");
                  setUrl(null);
                }}
              >
                Open link
              </button>
              <button
                type="button"
                className="a2ui-button"
                onClick={() => {
                  setUrl(null);
                }}
              >
                Cancel
              </button>
            </div>
          </div>
        ) : null}
        <div
          role="status"
          className={status === "failed" ? "a2ui-error" : "a2ui-confirmation"}
        >
          {closed
            ? "Closed"
            : sent
              ? "Sent"
              : !enabled
                ? "Agent is off"
                : status === "sending"
                  ? "Sending…"
                  : status === "failed"
                    ? problem
                    : null}
        </div>
      </div>
    </figure>
  );
}
