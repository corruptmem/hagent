/**
 * The bound of the live views of a page (TASK-317). A live view is a frame
 * that runs code of an agent, so a chat with many views must not run them all.
 *
 * A view gets a place when it comes into sight. When all places are taken, the
 * oldest view out of sight closes. When all of them are in sight, the new one
 * waits for a press.
 */

/** The live frames at the same time. */
export const MAX_LIVE = 3;
/** A view has this time to save its state before its frame goes. */
const CLOSE_MS = 500;

/**
 * `off`: no frame. `waiting`: in sight, with no free place. `live`: the frame
 * runs. `closing`: the view got the word that its frame goes.
 */
export type SlotState = "off" | "waiting" | "live" | "closing";

interface Slot {
  el: Element;
  seen: boolean;
  state: SlotState;
  /** The view has no frame, because it failed. So it takes no place. */
  failed?: boolean;
}

/** In the order in which they became live. */
const slots = new Map<string, Slot>();
const listeners = new Set<() => void>();

function running(): [string, Slot][] {
  return [...slots].filter(([, s]) => s.state === "live" && !s.failed);
}

function close(id: string, slot: Slot) {
  slot.state = "closing";
  setTimeout(() => {
    closed(id);
  }, CLOSE_MS);
}

function open(id: string, slot: Slot) {
  slot.state = "live";
  slot.failed = false;
  slots.delete(id);
  slots.set(id, slot);
}

/** The newest message first: it is the last one in the page. */
function lowest([, a]: [string, Slot], [, b]: [string, Slot]): number {
  const after = a.el.compareDocumentPosition(b.el);
  return after & Node.DOCUMENT_POSITION_FOLLOWING ? 1 : -1;
}

function settle() {
  for (const [id, slot] of [...slots].sort(lowest)) {
    if (!slot.seen && slot.state === "waiting") slot.state = "off";
    if (!slot.seen || slot.state === "live" || slot.state === "closing")
      continue;
    const live = running();
    const hidden = live.find(([, s]) => !s.seen);
    if (live.length >= MAX_LIVE) {
      if (!hidden) {
        slot.state = "waiting";
        continue;
      }
      close(...hidden);
    }
    open(id, slot);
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

/** The person wants this view: the oldest live one closes. */
export function show(id: string) {
  const slot = slots.get(id);
  if (slot?.state !== "waiting") return;
  const live = running();
  const oldest = live[0];
  if (oldest && live.length >= MAX_LIVE) close(...oldest);
  open(id, slot);
  settle();
}

/** The view failed, or the person tries it again. */
export function setFailed(id: string, failed: boolean) {
  const slot = slots.get(id);
  if (!slot || (slot.failed ?? false) === failed) return;
  slot.failed = failed;
  const live = running();
  const oldest = live.find(([other]) => other !== id);
  if (oldest && live.length > MAX_LIVE) close(...oldest);
  settle();
}

/** The view is ready for the end of its frame. */
export function closed(id: string) {
  const slot = slots.get(id);
  if (slot?.state !== "closing") return;
  slot.state = "off";
  settle();
}

/** The message left the page. */
export function forget(id: string) {
  if (slots.delete(id)) settle();
}

export function stateOf(id: string): SlotState {
  return slots.get(id)?.state ?? "off";
}

export function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
