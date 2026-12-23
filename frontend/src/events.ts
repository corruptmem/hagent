import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { keys } from "./api/queries";
import { githubKey } from "./api/github";
import { machineChatKeys } from "./api/machineChat";
import { pinKeys } from "./api/pins";
import { budgetsKey } from "./api/usage";
import { wsUrl } from "./base";
import { createReloader } from "./reloader";
import { pulseConnection, pulseReady, pulseResume, pulseTick } from "./pulse";

interface ChangeEvent {
  topic: string;
  action: string;
  id: string;
  data?: Record<string, unknown>;
}

/**
 * Keep the query cache current with the change-event WebSocket.
 *
 * An event says only what changed, so the hook invalidates the matching
 * queries. After a reconnect it invalidates every query, because the app
 * does not repeat missed events (docs/api.md, "Change events").
 */
export function useChangeEvents(): void {
  const client = useQueryClient();

  useEffect(() => {
    if (typeof WebSocket === "undefined") return;
    let socket: WebSocket | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let delay = 1000;
    let stopped = false;
    let first = true;
    const reloader = createReloader(client);

    const connect = () => {
      pulseConnection("connecting");
      socket = new WebSocket(wsUrl("api/events"));
      socket.onmessage = (message: MessageEvent<string>) => {
        let event: ChangeEvent;
        try {
          event = JSON.parse(message.data) as ChangeEvent;
        } catch {
          return;
        }
        if (event.topic === "pulse") {
          // The responsiveness of the app, each second (TASK-231.1). It
          // changes no data: it goes to the pulse store only.
          pulseTick(event.data);
        } else if (event.topic === "events" && event.action === "ready") {
          pulseReady(event.data);
          delay = 1000;
          if (!first) void client.invalidateQueries();
          first = false;
        } else if (event.topic === "agents") {
          void client.invalidateQueries({ queryKey: keys.agents });
          // A new agent needs its budget bar in the agent list (TASK-182).
          void client.invalidateQueries({ queryKey: budgetsKey });
          // The store list shows which agents attach each store.
          void client.invalidateQueries({ queryKey: keys.stores });
        } else if (event.topic === "skills") {
          void client.invalidateQueries({ queryKey: keys.skills });
        } else if (event.topic === "knowledge") {
          void client.invalidateQueries({ queryKey: keys.knowledge });
        } else if (event.topic === "github") {
          // The GitHub connection changed (TASK-66.11.1).
          void client.invalidateQueries({ queryKey: githubKey });
        } else if (event.topic === "settings") {
          void client.invalidateQueries({ queryKey: keys.settings });
          // The default budget of an agent follow
          // the settings.
          void client.invalidateQueries({ queryKey: keys.defaults });
          void client.invalidateQueries({ queryKey: keys.agents });
        } else if (event.topic === "invocations") {
          // New and finished invocations change the lists, the traces and
          // the cost.
          void client.invalidateQueries({ queryKey: keys.inspect });
          const agent = event.data?.agent_id;
          if (event.action === "finished" && typeof agent === "string") {
            // A confirmation of an output publishes no
            // outputs event, but changes the Outputs tab (TASK-111).
            void client.invalidateQueries({
              queryKey: keys.agentOutputs(agent),
            });
          }
        } else if (event.topic === "outputs") {
          // A managed output of the agent changed (task-64).
          void client.invalidateQueries({
            queryKey: keys.agentOutputs(event.id),
          });
        } else if (event.topic === "pins") {
          // An agent pinned or unpinned a chat message, or the operator
          // replied to a pin (TASK-158).
          void client.invalidateQueries({ queryKey: pinKeys.all });
        } else if (event.topic === "machine_chat") {
          // A machine agent posted or changed a message, or its inbox
          // changed (TASK-210.16).
          reloader.changed(machineChatKeys.agent(event.id));
        } else if (event.topic === "tools") {
          void client.invalidateQueries({ queryKey: keys.inspect });
        }
      };
      socket.onclose = () => {
        pulseConnection("closed");
        if (stopped) return;
        timer = setTimeout(connect, delay);
        delay = Math.min(delay * 2, 30_000);
      };
    };
    connect();
    // TASK-231.1: a sleep of the page is no stall of the app.
    const onVisible = () => {
      if (document.visibilityState === "visible") pulseResume();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      stopped = true;
      clearTimeout(timer);
      reloader.stop();
      socket?.close();
    };
  }, [client]);
}
