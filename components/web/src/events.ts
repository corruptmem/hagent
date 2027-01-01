import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { keys } from "./api/queries";
import { githubKey } from "./api/github";
import { chatsKey } from "./api/chats";
import { maintenanceKey, type Maintenance } from "./api/maintenance";
import { machineChatKeys } from "./api/machineChat";
import { pinKeys } from "./api/pins";
import { programsKey } from "./api/programs";
import { reloadReactions, roomKeys } from "./api/rooms";
import { readSession } from "./api/session";
import { budgetsKey } from "./api/usage";
import { wsUrl } from "./base";
import { contactBack, contactLost, lostContact } from "./connection";
import { textGrew } from "./harnesses/machine/liveText";
import { createReloader } from "./reloader";
import { checkVersion } from "./version";
import { pulseConnection, pulseReady, pulseResume, pulseTick } from "./pulse";

interface ChangeEvent {
  topic: string;
  action: string;
  id: string;
  data?: Record<string, unknown>;
}

/** After this time with no message, a socket with a pulse is dead. A phone can
 * lose its network and get no close event (TASK-267.3). */
export const SILENT_MS = 15_000;
/** The same for a page that shows again: a phone stops a page that it hides. */
const WAKE_SILENT_MS = 5_000;
const WATCH_MS = 5_000;
/** The `machine_chat` events that change no message of the list of chats. */
const NO_MESSAGE = new Set([
  "state",
  "options",
  "header",
  "traced",
  "leased",
  "acked",
]);
/** The `machine_chat` events that end an item of an inbox. */
const ITEM_ENDS = new Set(["acked", "ended", "failed", "removed", "stopped"]);

/**
 * Keep the query cache current with the change-event WebSocket.
 *
 * An event says only what changed, so the hook reloads the matching queries.
 * Each topic goes through the reloader, which limits the reloads of a query.
 * After a reconnect the hook invalidates every query, because the app does not
 * repeat missed events (docs/api.md, "Change events").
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
    // The last message of the app, and the start of the last attempt.
    let heardAt = Date.now();
    let triedAt = 0;
    // The socket opened, and it has a pulse each second.
    let open = false;
    let pulses = false;

    const connect = () => {
      clearTimeout(timer);
      timer = undefined;
      triedAt = Date.now();
      open = pulses = false;
      pulseConnection("connecting");
      socket = new WebSocket(wsUrl("api/events"));
      socket.onmessage = (message: MessageEvent<string>) => {
        heardAt = Date.now();
        let event: ChangeEvent;
        try {
          event = JSON.parse(message.data) as ChangeEvent;
        } catch {
          return;
        }
        if (event.topic === "pulse") {
          // The responsiveness of the app, each second (TASK-231.1). It
          // changes no data: it goes to the pulse store only.
          pulses = true;
          pulseTick(event.data);
        } else if (event.topic === "events" && event.action === "ready") {
          pulseReady(event.data);
          delay = 1000;
          open = true;
          // The first socket can fail too, and the first requests with it.
          const again = !first || lostContact() !== null;
          first = false;
          contactBack();
          if (again) {
            void client.invalidateQueries();
            void checkVersion();
          } else {
            // The app can change between the first reads and this listener,
            // with no event (TASK-292.41). So each query reads once more,
            // after the load that runs.
            reloader.changed([]);
          }
        } else if (event.topic === "agents") {
          reloader.changed(keys.agents);
          // An agent that is off takes no item again (TASK-293.7).
          if (event.id) reloader.changed(machineChatKeys.agent(event.id));
          // A new agent needs its budget bar in the agent list (TASK-182).
          reloader.changed(budgetsKey);
          // The name and the state of a member, and the end of a deleted one.
          reloader.changed(roomKeys.rooms);
          // The agents that start at the end of the maintenance mode (TASK-288).
          const mode = client.getQueryData<Maintenance>(maintenanceKey);
          if (mode?.current) reloader.changed(maintenanceKey);
        } else if (event.topic === "skills") {
          reloader.changed(keys.skills);
        } else if (event.topic === "github") {
          // The GitHub connection changed (TASK-66.11.1).
          reloader.changed(githubKey);
        } else if (event.topic === "maintenance") {
          // A planned shutdown or the maintenance mode changed (TASK-288).
          reloader.changed(maintenanceKey);
        } else if (event.topic === "programs") {
          // A program connected, or its access changed (TASK-274).
          reloader.changed(programsKey);
        } else if (event.topic === "settings") {
          reloader.changed(keys.settings);
          // The default budget of an agent follow
          // the settings.
          reloader.changed(keys.defaults);
          reloader.changed(keys.agents);
        } else if (event.topic === "invocations") {
          // New and finished invocations change the lists, the traces and
          // the cost.
          reloader.changed(keys.inspect);
          // A mention in a room can end with its invocation (TASK-268.3).
          if (event.action === "finished") reloader.changed(roomKeys.mentions);
          const agent = event.data?.agent_id;
          if (event.action === "finished" && typeof agent === "string") {
            // A confirmation of an output publishes no
            // outputs event, but changes the Outputs tab (TASK-111).
            reloader.changed(keys.agentOutputs(agent));
          }
        } else if (event.topic === "outputs" || event.topic === "inputs") {
          // A managed output or input of the agent changed (task-64, TASK-271).
          reloader.changed(keys.agentOutputs(event.id));
        } else if (event.topic === "pins") {
          // An agent pinned or unpinned a chat message, or the operator
          // replied to a pin (TASK-158).
          reloader.changed(pinKeys.all);
        } else if (event.topic === "machine_chat") {
          // A machine agent posted or changed a message, or its inbox
          // changed (TASK-210.16).
          reloader.changed(machineChatKeys.agent(event.id));
          if (!NO_MESSAGE.has(event.action)) reloader.changed(chatsKey);
          // An invocation can end before its item, so the item counts too.
          if (ITEM_ENDS.has(event.action)) reloader.changed(roomKeys.mentions);
        } else if (event.topic === "machine_text") {
          // The new part of a text: the one event with content (TASK-310).
          textGrew(client, event.id, event.data);
        } else if (event.topic === "rooms" && event.action === "reaction") {
          // It changes one message and nothing in the list (TASK-276).
          const message = event.data?.message_id;
          if (typeof message === "number")
            void reloadReactions(client, event.id, message);
        } else if (event.topic === "rooms") {
          // An open room sees in the list that it has a new message.
          reloader.changed(roomKeys.rooms);
          // A new grant of a person shows old texts to the agent.
          if (event.action === "members")
            reloader.changed(roomKeys.messages(event.id));
        } else if (event.topic === "chats") {
          // A person read a chat, maybe on another device (TASK-267.3).
          reloader.changed(chatsKey);
        } else if (event.topic === "tools") {
          reloader.changed(keys.inspect);
        }
      };
      socket.onclose = () => {
        open = false;
        pulseConnection("closed");
        if (stopped) return;
        contactLost(heardAt);
        // A script cannot see why the app refused a WebSocket. So ask with a
        // request: with no session, it opens the login page (TASK-267.1).
        readSession().catch(() => undefined);
        timer = setTimeout(connect, delay);
        delay = Math.min(delay * 2, 30_000);
      };
    };
    /** Connect now, when the socket is gone or silent for `limit`. */
    const revive = (limit: number) => {
      const silent = Date.now() - Math.max(heardAt, triedAt) > limit;
      if (timer === undefined && !(silent && (pulses || !open))) return;
      if (socket) {
        // A dead socket can close much later.
        socket.onmessage = null;
        socket.onclose = null;
        socket.close();
      }
      contactLost(heardAt);
      delay = 1000;
      connect();
    };
    connect();
    // TASK-231.1: a sleep of the page is no stall of the app.
    const onVisible = () => {
      if (document.visibilityState !== "visible") return;
      pulseResume();
      revive(WAKE_SILENT_MS);
    };
    const onOnline = () => {
      revive(WAKE_SILENT_MS);
    };
    // The app can still answer, for example on the same computer. So try it.
    const onOffline = () => {
      revive(-1);
    };
    // An app with a fault that closes each socket keeps its delay: the watch
    // looks only at a socket that is there.
    // A socket that does not open counts also on a hidden page: a browser opens
    // the sockets to one address one at a time, so it blocks the other tabs
    // (TASK-273).
    const watch = setInterval(() => {
      if (timer !== undefined) return;
      if (document.visibilityState === "visible" || !open) revive(SILENT_MS);
    }, WATCH_MS);
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
      clearInterval(watch);
      stopped = true;
      clearTimeout(timer);
      reloader.stop();
      socket?.close();
    };
  }, [client]);
}
