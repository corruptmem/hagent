import { useEffect, useRef, type KeyboardEvent, type RefObject } from "react";

const FOCUSABLE =
  'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * The focus rules of a modal box. On mount the focus moves to the first
 * control in the box (or the box). On unmount it goes back to the element
 * that had it. The returned key handler closes on Escape and keeps the Tab
 * key inside the box. An Escape that an inner popup already handled
 * (`defaultPrevented`) does not close the box.
 *
 * `enabled` false turns the rules off, for a box that is modal only at
 * some widths (TASK-183). The rules start when it changes to true and stop
 * when it changes to false. A change keeps a focus that is in the box.
 */
export function useModalFocus(
  ref: RefObject<HTMLElement | null>,
  onClose: () => void,
  enabled = true,
): (e: KeyboardEvent) => void {
  const close = useRef(onClose);
  // The element that gets the focus back. A ref, because React runs an
  // effect two times in its strict mode: at the second run, the focus is in
  // the box already.
  const opener = useRef<Element | null>(null);
  useEffect(() => {
    close.current = onClose;
  });

  useEffect(() => {
    if (!enabled) return;
    const active = document.activeElement;
    const box = ref.current;
    // A box that turns modal while the focus is in it (a resize) keeps
    // that focus, so the next key does not press the first control.
    if (!box?.contains(active)) {
      opener.current = active;
      const first = box?.querySelector<HTMLElement>(FOCUSABLE);
      (first ?? box)?.focus();
    }
    return () => {
      // A box that stays mounted but stops being modal keeps the focus.
      if (box?.isConnected && box.contains(document.activeElement)) return;
      const previous = opener.current;
      if (previous instanceof HTMLElement && previous.isConnected) {
        previous.focus();
      }
    };
  }, [ref, enabled]);

  return (e: KeyboardEvent) => {
    if (!enabled) return;
    if (e.key === "Escape") {
      if (e.defaultPrevented) return;
      e.preventDefault();
      e.stopPropagation();
      close.current();
      return;
    }
    if (e.key !== "Tab" || !ref.current) return;
    const items = [...ref.current.querySelectorAll<HTMLElement>(FOCUSABLE)];
    const first = items[0];
    const last = items[items.length - 1];
    if (!first || !last) return;
    if (e.shiftKey && document.activeElement === first) {
      e.preventDefault();
      last.focus();
    } else if (!e.shiftKey && document.activeElement === last) {
      e.preventDefault();
      first.focus();
    }
  };
}
