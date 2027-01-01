import { A2uiSurface, type ReactCatalogComponent } from "@a2ui/react";
import {
  MessageProcessor,
  type ActionPayload,
  type ProcessableMessage,
} from "@a2ui/web_core";
import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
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
  ) : (
    <p role="status">This page cannot show the panel.</p>
  );
}

type Press = Parameters<typeof machineChatApi.panelAction>[2];

function Receipt({ panel, checked }: { panel: ChatPanel; checked: Checked }) {
  const receipt = panel.submission;
  return (
    <div role="status">
      {receipt?.user_name ? (
        <>
          Sent by <bdi>{nameText(receipt.user_name)}</bdi>
        </>
      ) : (
        "Sent"
      )}
      {Object.entries(receipt?.values ?? {}).map(([id, value]) => {
        const comp = checked.defs.get(id);
        if (!comp) return null;
        const label = typeof comp.label === "string" ? comp.label : id;
        const options = Array.isArray(comp.options)
          ? (comp.options as { value: string; label: string }[])
          : [];
        const text =
          typeof value === "number"
            ? String(value)
            : value
                .map(
                  (key) =>
                    options.find((opt) => opt.value === key)?.label || key,
                )
                .join(", ") || "None";
        return (
          <div key={id}>
            {visible(label)}: {visible(text)}
          </div>
        );
      })}
    </div>
  );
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
  const request = useRef<Press | null>(null);
  const [retry, setRetry] = useState<Press | null>(null);
  const linkCheck = useRef<HTMLDivElement>(null);
  const retryButton = useRef<HTMLButtonElement>(null);
  const version = useRef(panel.data_revision);
  const closed = panel.state === "closed";
  const address = useMemo(
    () =>
      enabled && !closed
        ? { agent: agentId, message: messageId, revision: panel.revision }
        : null,
    [agentId, messageId, panel.revision, enabled, closed],
  );
  const sent =
    !!panel.submission || panel.state === "sent" || status === "sent";
  const submitted = sent && panel.mode === "once";
  const locked =
    !enabled || retry !== null || closed || submitted || status === "sending";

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
    if (!url) return;
    const opener = document.activeElement;
    linkCheck.current?.focus();
    return () => {
      if (opener instanceof HTMLElement) opener.focus();
    };
  }, [url]);

  useLayoutEffect(() => {
    if (retry) retryButton.current?.focus();
  }, [retry]);

  const send = useCallback(
    (press: Press) => {
      if (request.current) return;
      const attempt = { ...press };
      request.current = attempt;
      setRetry(null);
      setStatus("sending");
      function fail(error?: unknown) {
        if (request.current !== attempt) return;
        request.current = null;
        setStatus("failed");
        if (
          error instanceof ApiError &&
          error.status >= 400 &&
          error.status < 500
        ) {
          setProblem(
            error.code === "conflict"
              ? "This panel changed or closed. Check the latest message."
              : error.message,
          );
        } else {
          // After an uncertain outcome, only retry the original press, even
          // if the agent has since sent new data for this surface.
          setRetry(attempt);
          setProblem("No reply from hagent.");
        }
      }
      const timeout = setTimeout(fail, 15000);
      void machineChatApi
        .panelAction(agentId, messageId, attempt)
        .then(() => {
          if (request.current !== attempt) return;
          request.current = null;
          setStatus("sent");
        })
        .catch(fail)
        .finally(() => {
          clearTimeout(timeout);
        });
    },
    [agentId, messageId],
  );

  useLayoutEffect(() => {
    if (!view) return;
    return view.listen({
      url: showLink,
      action: (event) => {
        if (locked || request.current) return;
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
        send({
          revision: panel.revision,
          data_revision: panel.data_revision,
          key: newSendId(),
          action,
        });
      },
    });
  }, [view, locked, send, panel.revision, panel.data_revision]);

  if (!view) return <p role="status">This page cannot show the panel.</p>;
  const sender = nameText(agentName);
  const host = url ? panelUrlHost(url) : null;
  return (
    <figure
      data-hold={panel.state === "open" && !submitted ? messageId : undefined}
      className="a2ui-frame"
      aria-label={"Panel from " + sender}
    >
      <figcaption className="a2ui-frame-head">
        <Icon name="nodes" size={14} />
        <span>
          Panel from <bdi>{sender}</bdi>
        </span>
      </figcaption>
      <div className="a2ui-panel">
        {submitted ? (
          <Receipt panel={panel} checked={checked} />
        ) : (
          <>
            <PanelRuntimeContext
              value={{
                address,
                onLink: showLink,
                actionBusy: locked,
                sending: status === "sending",
                insideButton: false,
              }}
            >
              <A2uiSurface surface={view.surface} />
            </PanelRuntimeContext>
            {url ? (
              <div
                ref={linkCheck}
                tabIndex={-1}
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
              className={
                status === "failed" ? "a2ui-error" : "a2ui-confirmation"
              }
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
              {retry ? (
                <button
                  ref={retryButton}
                  type="button"
                  className="a2ui-button"
                  onClick={() => {
                    send(retry);
                  }}
                >
                  Retry
                </button>
              ) : null}
            </div>
          </>
        )}
      </div>
    </figure>
  );
}
