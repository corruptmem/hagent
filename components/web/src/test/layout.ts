/**
 * A layout fake for the virtual chat list (task-44).
 *
 * jsdom has no layout: each size is 0 and `scrollTop` stays 0. The chat
 * list (`.chat-scroll` with `.chat-row` items) needs sizes to decide
 * which rows to render. This fake gives only those elements sizes, so
 * other screens keep the jsdom behaviour:
 *
 * - The scroll box is `layout.view` px high. Its content height is the
 *   height that the virtualizer writes on `.chat-list`.
 * - A row is as high as the estimate of the chat list for its kind:
 *   `layout.message` for a chat message, `layout.system` for a system
 *   row, `layout.epoch` for an epoch marker and `layout.pending` for a
 *   message on its way. A test can change these
 *   values to make the measured size differ from the estimate.
 * - The chat of a machine agent (`.machine-chat-list`) is not virtual. Its
 *   content height is `layout.machine`, 0 unless a test sets it.
 * - `scrollTop` and `scrollTo` keep a value from 0 to the maximum, and
 *   `scrollTo` sends a `scroll` event, as a browser does.
 */
export const LAYOUT = {
  view: 600,
  width: 480,
  message: 180,
  system: 48,
  epoch: 72,
  pending: 120,
  /** A day line (task-56). 0 keeps the height sums of the tests simple. */
  day: 0,
  /** The content height of the machine chat list (TASK-249). */
  machine: 0,
};
export const layout = { ...LAYOUT };

const tops = new WeakMap<Element, number>();

function isScroller(el: Element): boolean {
  return el.classList.contains("chat-scroll");
}

function isRow(el: Element): boolean {
  return el.classList.contains("chat-row");
}

function contentHeight(el: Element): number {
  const list = el.querySelector<HTMLElement>(".chat-list");
  if (list) return Number.parseFloat(list.style.height) || 0;
  return el.querySelector(".machine-chat-list") ? layout.machine : 0;
}

function maxTop(el: Element): number {
  return Math.max(0, contentHeight(el) - layout.view);
}

function rowHeight(el: Element): number {
  const kind = el.firstElementChild?.classList;
  if (kind?.contains("chat-system")) return layout.system;
  if (kind?.contains("chat-epoch")) return layout.epoch;
  if (kind?.contains("chat-pending")) return layout.pending;
  if (kind?.contains("chat-day")) return layout.day;
  return layout.message;
}

/** Replace a getter (and setter) of `HTMLElement.prototype`. */
function patch(
  name: string,
  get: (el: HTMLElement, base: () => number) => number,
  set?: (el: HTMLElement, value: number, base: (v: number) => void) => void,
) {
  const proto = HTMLElement.prototype;
  const original =
    Object.getOwnPropertyDescriptor(proto, name) ??
    Object.getOwnPropertyDescriptor(Element.prototype, name);
  Object.defineProperty(proto, name, {
    configurable: true,
    get(this: HTMLElement) {
      return get(this, () => Number(original?.get?.call(this) ?? 0));
    },
    set(this: HTMLElement, value: number) {
      const base = (v: number) => original?.set?.call(this, v);
      if (set) set(this, value, base);
      else base(value);
    },
  });
}

let installed = false;

/** Install the fake once for the whole test run. */
export function installLayout() {
  if (installed) return;
  installed = true;
  patch("clientHeight", (el, base) => (isScroller(el) ? layout.view : base()));
  patch("clientWidth", (el, base) => (isScroller(el) ? layout.width : base()));
  patch("scrollHeight", (el, base) =>
    isScroller(el) ? Math.max(layout.view, contentHeight(el)) : base(),
  );
  patch("offsetHeight", (el, base) => (isRow(el) ? rowHeight(el) : base()));
  patch(
    "scrollTop",
    (el, base) => (isScroller(el) ? (tops.get(el) ?? 0) : base()),
    (el, value, base) => {
      if (isScroller(el)) {
        tops.set(el, Math.min(Math.max(0, value), maxTop(el)));
      } else {
        base(value);
      }
    },
  );
  const original = Object.getOwnPropertyDescriptor(
    Element.prototype,
    "scrollTo",
  )?.value as ((...args: unknown[]) => void) | undefined;
  Object.defineProperty(HTMLElement.prototype, "scrollTo", {
    configurable: true,
    writable: true,
    value(this: HTMLElement, ...args: unknown[]) {
      if (!isScroller(this)) {
        original?.apply(this, args);
        return;
      }
      const first = args[0];
      const top =
        typeof first === "object" && first !== null
          ? (first as ScrollToOptions).top
          : (args[1] as number | undefined);
      if (top === undefined) return;
      this.scrollTop = top;
      this.dispatchEvent(new Event("scroll"));
    },
  });
}
