/**
 * Guards against a press that was meant for something else (TASK-292.16).
 *
 * The chat and the lists change while the operator looks at them: a new card
 * or row can put its button where the operator read another one. So a press
 * counts only on a button that stayed at its place for a short time
 * (`SettledButton`), and the chat does not move while the pointer or a finger
 * is on an open request card (`useHeldCard`).
 */
import {
  useCallback,
  useMemo,
  useRef,
  type PointerEvent,
  type TouchEvent,
} from "react";

/** The time that a button must stay still before a press counts. */
export const SETTLE_MS = 500;

/** A test sets the time and the clock. */
export const settle = { ms: SETTLE_MS, now: () => performance.now() };

/** How often the place of each watched button is read. */
const LOOK_MS = 100;

/** A move of the centre by less than this is no move (px). */
const SLACK = 1;

interface Seen {
  x: number;
  y: number;
  since: number;
}

const watched = new Map<Element, Seen>();
let timer: number | undefined;

/** The centre: the press effect scales a button around it. */
function centre(el: Element): { x: number; y: number } {
  const box = el.getBoundingClientRect();
  return { x: box.left + box.width / 2, y: box.top + box.height / 2 };
}

function look(seen: Seen, el: Element) {
  const { x, y } = centre(el);
  if (Math.abs(x - seen.x) < SLACK && Math.abs(y - seen.y) < SLACK) return;
  seen.x = x;
  seen.y = y;
  seen.since = settle.now();
}

/** Watch the place of `el` from now on. The result ends the watch. */
export function watch(el: Element): () => void {
  watched.set(el, { ...centre(el), since: settle.now() });
  timer ??= window.setInterval(() => {
    watched.forEach(look);
  }, LOOK_MS);
  return () => {
    watched.delete(el);
    if (watched.size === 0) {
      window.clearInterval(timer);
      timer = undefined;
    }
  };
}

/** True when `el` stayed at its place for the settle time. */
export function isSettled(el: Element): boolean {
  const seen = watched.get(el);
  if (!seen) return false;
  look(seen, el);
  return settle.now() - seen.since >= settle.ms;
}

/**
 * The mark of a card that the chat must not move under a press. Its value is
 * the ID of the request: the hold stays when the card mounts again in another
 * place.
 */
const HOLD = "data-hold";

function cardOf(target: EventTarget): string | null {
  return target instanceof Element
    ? (target.closest(`[${HOLD}]`)?.getAttribute(HOLD) ?? null)
    : null;
}

/**
 * The open request card under the mouse pointer or a finger. `handlers` go on
 * the element that scrolls; `held` says if there is such a card now.
 */
export function useHeldCard() {
  const pointer = useRef<string | null>(null);
  const finger = useRef<string | null>(null);
  const handlers = useMemo(() => {
    const lift = (e: TouchEvent) => {
      if (e.touches.length === 0) finger.current = null;
    };
    return {
      onPointerOver: (e: PointerEvent) => {
        if (e.pointerType !== "touch") pointer.current = cardOf(e.target);
      },
      onPointerLeave: (e: PointerEvent) => {
        if (e.pointerType !== "touch") pointer.current = null;
      },
      // Touch events, not pointer events: a scroll cancels the pointer while
      // the finger stays down.
      onTouchStart: (e: TouchEvent) => {
        finger.current = cardOf(e.target);
      },
      onTouchEnd: lift,
      onTouchCancel: lift,
    };
  }, []);
  const held = useCallback(
    () =>
      [...document.querySelectorAll(`[${HOLD}]`)].some((card) => {
        const id = card.getAttribute(HOLD);
        return id === pointer.current || id === finger.current;
      }),
    [],
  );
  return { handlers, held };
}
