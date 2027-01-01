import { wsUrl } from "../../base";

export interface Address {
  agent: string;
  message: string;
  revision: number;
}
type Ref = Omit<Address, "agent"> & { component: string };

interface Reading {
  name: string;
  unit: string;
  state?: string;
  loading?: boolean;
  unavailable?: boolean;
  limit?: boolean;
  fragmented?: boolean;
  measure?: "mean" | "state" | "sum" | "change";
  points?: [number, string | number | null][];
  zone?: string;
  end?: number;
}
export type Result = Reading | null | "limit" | undefined;
type Listener = (value: Result) => void;

const chats = new Map<string, Subscription>();
const LIMIT = 24;

function keyOf({ message, revision, component }: Ref) {
  return JSON.stringify({ message, revision, component });
}

// All panels of one chat use the same socket. Only component references
// cross it from the browser. Values never enter the A2UI model or a cache.
class Subscription {
  private readonly visible = new Map<Listener, Ref>();
  private socket?: WebSocket | undefined;
  private scheduled = false;
  private timer?: ReturnType<typeof setTimeout> | undefined;
  private selection = "";
  private selected = new Set<string>();
  private scroll?: ReturnType<typeof setTimeout> | undefined;
  private subscribers = new Set<Listener>();

  constructor(private readonly agent: string) {}

  watch(ref: Ref, listener: Listener) {
    this.visible.set(listener, ref);
    this.schedule();
    return () => {
      this.visible.delete(listener);
      this.subscribers.delete(listener);
      this.schedule();
    };
  }

  private schedule() {
    if (this.scheduled) return;
    this.scheduled = true;
    queueMicrotask(() => {
      this.scheduled = false;
      if (this.socket && this.visible.size) {
        this.scroll ??= setTimeout(() => {
          this.scroll = undefined;
          this.update();
        }, 200);
      } else this.update();
    });
  }

  private update() {
    const unique = new Set<string>();
    for (const [listener, ref] of this.visible) {
      const key = keyOf(ref);
      if (unique.size < LIMIT || unique.has(key)) unique.add(key);
      else listener("limit");
    }
    if (!unique.size) {
      chats.delete(this.agent);
      this.disconnect();
      return;
    }
    const next = "[" + Array.from(unique).join(",") + "]";
    const unchanged =
      this.socket &&
      next === this.selection &&
      Array.from(this.visible.keys()).every((listener) =>
        this.subscribers.has(listener),
      );
    this.subscribers = new Set(this.visible.keys());
    if (unchanged) return;
    this.selected = unique;
    this.selection = next;
    if (this.socket) {
      if (this.socket.readyState === WebSocket.OPEN) this.socket.send(next);
      return;
    }
    const socket = new WebSocket(
      wsUrl(`api/agents/${this.agent}/machine/panel-values`),
    );
    this.socket = socket;
    const lost = () => {
      if (socket !== this.socket) return;
      this.disconnect();
      for (const listener of this.visible.keys()) listener(null);
      this.timer = setTimeout(() => {
        this.schedule();
      }, 3000);
    };
    const arm = () => {
      clearTimeout(this.timer);
      this.timer = setTimeout(lost, 15000);
    };
    arm();
    socket.onopen = () => {
      if (this.socket === socket) socket.send(this.selection);
    };
    socket.onmessage = (event: MessageEvent<string>) => {
      if (this.socket !== socket) return;
      arm();
      if (!event.data) return;
      const frame = JSON.parse(event.data) as { refs: Ref[]; values: Result[] };

      const byId = new Map(
        frame.refs.map((ref, i) => [keyOf(ref), frame.values[i]]),
      );
      for (const [listener, ref] of this.visible) {
        const key = keyOf(ref);
        if (!this.selected.has(key) || !byId.has(key)) continue;
        const value = byId.get(key);
        listener(value && value !== "limit" && value.limit ? "limit" : value);
      }
    };
    socket.onclose = lost;
  }

  private disconnect() {
    clearTimeout(this.scroll);
    this.scroll = undefined;
    clearTimeout(this.timer);
    const socket = this.socket;
    this.socket = undefined;
    socket?.close();
  }
}

export function observeValue(
  element: HTMLElement,
  address: Address,
  component: string,
  listener: Listener,
) {
  const { agent, message, revision } = address;
  let stop: (() => void) | undefined;
  let intersects = false;
  function update() {
    if (!intersects || document.hidden) {
      stop?.();
      stop = undefined;
      listener(undefined);
    } else if (!stop) {
      const chat = chats.get(agent) ?? new Subscription(agent);
      chats.set(agent, chat);
      stop = chat.watch({ message, revision, component }, listener);
    }
  }
  const observer = new IntersectionObserver((entries) => {
    intersects = entries.at(-1)?.isIntersecting ?? false;
    update();
  });
  observer.observe(element);
  document.addEventListener("visibilitychange", update);
  return () => {
    document.removeEventListener("visibilitychange", update);
    observer.disconnect();
    stop?.();
  };
}
