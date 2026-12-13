import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { codeKeys } from "./api/code";
import { keys } from "./api/queries";
import { githubKey } from "./api/github";
import { guardedKey } from "./api/guarded";
import { machineChatKeys } from "./api/machineChat";
import { pinKeys } from "./api/pins";
import { transcriptKeys } from "./api/transcript";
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

/** The time that the pipeline refreshes of a burst of events wait. */
export const PIPELINE_COALESCE_MS = 300;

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
    // The pipeline refreshes that wait, by agent: true reloads every
    // pipeline query of the agent, false only its handler statistics. A
    // burst of events (one rules event for each handler of a change, or
    // many finished invocations) gives one reload.
    const pending = new Map<string, boolean>();
    let flushTimer: ReturnType<typeof setTimeout> | undefined;
    const flush = () => {
      flushTimer = undefined;
      for (const [agent, all] of pending) {
        void client.invalidateQueries({
          queryKey: all ? keys.agentPipeline(agent) : keys.pipelineStats(agent),
          exact: !all,
        });
      }
      pending.clear();
    };
    const pipelineRefresh = (agent: string, all: boolean) => {
      pending.set(agent, (pending.get(agent) ?? false) || all);
      flushTimer ??= setTimeout(flush, PIPELINE_COALESCE_MS);
    };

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
          // The workspace quota comes from the definition.
          void client.invalidateQueries({ queryKey: keys.workspaces });
        } else if (event.topic === "workspaces") {
          void client.invalidateQueries({ queryKey: keys.workspaces });
        } else if (event.topic === "skills") {
          void client.invalidateQueries({ queryKey: keys.skills });
          void client.invalidateQueries({ queryKey: keys.librarySkills });
        } else if (event.topic === "knowledge") {
          void client.invalidateQueries({ queryKey: keys.knowledge });
        } else if (event.topic === "github") {
          // The GitHub connection changed (TASK-66.11.1).
          void client.invalidateQueries({ queryKey: githubKey });
        } else if (event.topic === "settings") {
          void client.invalidateQueries({ queryKey: keys.settings });
          // The inherited prompts and the default budget of an agent follow
          // the settings.
          void client.invalidateQueries({ queryKey: keys.defaults });
          void client.invalidateQueries({ queryKey: keys.agents });
          // The default workspace quota is a setting.
          void client.invalidateQueries({ queryKey: keys.workspaces });
        } else if (event.topic === "invocations") {
          // New and finished invocations change the lists, the traces and
          // the cost.
          void client.invalidateQueries({ queryKey: keys.inspect });
          // A finished invocation changes the handler statistics only.
          const agent = event.data?.agent_id;
          if (event.action === "finished" && typeof agent === "string") {
            pipelineRefresh(agent, false);
            // A confirmation or a shadow write of an output publishes no
            // outputs event, but changes the Outputs tab (TASK-111).
            void client.invalidateQueries({
              queryKey: keys.agentOutputs(agent),
            });
          }
        } else if (event.topic === "pipeline") {
          // The app also sends a rules event for the same change.
          pipelineRefresh(event.id, true);
        } else if (event.topic === "rules") {
          void client.invalidateQueries({ queryKey: keys.rules });
          // A handler change adds a pipeline version of that agent.
          const agent = event.data?.agent_id;
          if (
            typeof agent === "string" &&
            event.action !== "backtest_finished"
          ) {
            pipelineRefresh(agent, true);
          }
        } else if (event.topic === "outputs") {
          // A managed output of the agent changed (task-64).
          void client.invalidateQueries({
            queryKey: keys.agentOutputs(event.id),
          });
        } else if (event.topic === "code_wakes") {
          // A conversation turn of a code agent started or ended (TASK-72).
          void client.invalidateQueries({
            queryKey: transcriptKeys.head(event.id),
          });
          // A conversation turn of a code agent is an invocation row
          // (TASK-71): the lists, the traces and the cost change. A cache
          // expiry compaction adds a provider call (TASK-99).
          if (
            event.action === "turn_started" ||
            event.action === "turn_ended" ||
            event.action === "cache_compaction_ended"
          )
            void client.invalidateQueries({ queryKey: keys.inspect });
          // The app records the changes of the guarded paths in a turn
          // (TASK-109).
          // A turn commits to the repository of the agent. The Code tab
          // has no change event of its own (TASK-185).
          if (event.action === "turn_ended") {
            void client.invalidateQueries({
              queryKey: guardedKey(event.id),
            });
            void client.invalidateQueries({ queryKey: codeKeys.all(event.id) });
          }
        } else if (event.topic === "pins") {
          // A code agent pinned or unpinned a chat message, or the operator
          // replied to a pin (TASK-158).
          void client.invalidateQueries({ queryKey: pinKeys.all });
          // A pin of handler code posts a chat message with no turn: the
          // newest page of the chat shows it.
          if (event.action === "pinned")
            void client.invalidateQueries({
              queryKey: transcriptKeys.head(event.id),
            });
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
      clearTimeout(flushTimer);
      reloader.stop();
      socket?.close();
    };
  }, [client]);
}
