/**
 * The bound of the live views of a page (TASK-317). A live view is a frame
 * that runs code of an agent, so a chat with many views must not run them all.
 *
 * A view gets a place when it comes into sight. When all places are taken, the
 * oldest view out of sight closes. When all of them are in sight, the new one
 * waits for a press. A frame that closes keeps its place until it is gone.
 */

/** The frames at the same time, with the frames that close. */
export const MAX_LIVE = 3;
/** A view has this time to save its state before its frame goes. */
const CLOSE_MS = 500;

/**
 * `off`: no frame. `waiting`: in sight, with no free place. `queued`: it gets the
 * place of a frame that closes. `live`: the frame runs. `closing`: the view got the
 * word that its frame goes. `failed`: no frame, and `reasonOf` says why.
 */
export type SlotState =
  "off" | "waiting" | "queued" | "live" | "closing" | "failed";

interface Slot {
  el: Element;
  seen: boolean;
  state: SlotState;
  /** The person asked for this view. */
  wanted?: boolean;
  /** The code of the reason (`VIEW_TEXT`). */
  reason?: string;
  timer?: ReturnType<typeof setTimeout>;
}

/** In the order in which they became live. */
const slots = new Map<string, Slot>();
const listeners = new Set<() => void>();

function inState(state: SlotState): [string, Slot][] {
  return [...slots].filter(([, s]) => s.state === state);
}

function close(id: string, slot: Slot) {
  slot.state = "closing";
  slot.timer = setTimeout(() => {
    closed(id);
  }, CLOSE_MS);
}

function open(id: string, slot: Slot) {
  slot.state = "live";
  slot.wanted = false;
  slots.delete(id);
  slots.set(id, slot);
}

/** The view that the person wants comes first, then the newest message. */
function first([, a]: [string, Slot], [, b]: [string, Slot]): number {
  if (a.wanted !== b.wanted && (a.wanted || b.wanted)) return a.wanted ? -1 : 1;
  const after = a.el.compareDocumentPosition(b.el);
  return after & Node.DOCUMENT_POSITION_FOLLOWING ? 1 : -1;
}

function settle() {
  let free = MAX_LIVE - inState("live").length - inState("closing").length;
  // The places that come free soon, with no view for them yet.
  let soon = inState("closing").length;
  for (const [id, slot] of [...slots].sort(first)) {
    if (!["off", "waiting", "queued"].includes(slot.state)) continue;
    if (!slot.seen) {
      slot.state = "off";
      slot.wanted = false;
      continue;
    }
    if (free > 0) {
      free -= 1;
      open(id, slot);
      continue;
    }
    if (soon === 0) {
      const live = inState("live");
      const goes =
        live.find(([, s]) => !s.seen) ?? (slot.wanted ? live[0] : undefined);
      if (!goes) {
        slot.state = "waiting";
        continue;
      }
      close(...goes);
      soon += 1;
    }
    soon -= 1;
    slot.state = "queued";
  }
  for (const listener of listeners) listener();
}

let timer: ReturnType<typeof setTimeout> | undefined;

/** The view came into sight or left it. */
export function seen(id: string, el: Element, inSight: boolean) {
  const slot = slots.get(id) ?? { el, seen: false, state: "off" };
  slot.seen = inSight;
  slots.set(id, slot);
  // All views of a new page come into sight together: choose between them.
  clearTimeout(timer);
  timer = setTimeout(settle);
}

/** The person wants this view, or tries it again: the oldest live one can close. */
export function show(id: string) {
  const slot = slots.get(id);
  if (slot?.state !== "waiting" && slot?.state !== "failed") return;
  slot.state = "off";
  slot.wanted = true;
  settle();
}

/** The view cannot show. Its frame goes at once, and its place is free. */
export function fail(id: string, reason: string) {
  const slot = slots.get(id);
  if (slot?.state !== "live" && slot?.state !== "closing") return;
  clearTimeout(slot.timer);
  slot.state = "failed";
  slot.reason = reason;
  settle();
}

/** The view is ready for the end of its frame. */
export function closed(id: string) {
  const slot = slots.get(id);
  if (slot?.state !== "closing") return;
  clearTimeout(slot.timer);
  slot.state = "off";
  settle();
}

/** The message left the page. */
export function forget(id: string) {
  clearTimeout(slots.get(id)?.timer);
  if (slots.delete(id)) settle();
}

export function stateOf(id: string): SlotState {
  return slots.get(id)?.state ?? "off";
}

export function reasonOf(id: string): string {
  return slots.get(id)?.reason ?? "other";
}

export function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
