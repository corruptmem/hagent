/**
 * The focus in a list whose rows change or go away (TASK-210.26). An element
 * with the focus can leave the page: the operator removed its row, or its
 * card opened. The browser then gives the focus to the page, and a keyboard
 * user starts again at the top. This hook gives it to the same row, else to
 * the next row, else to the heading of the panel.
 *
 * A row has `data-row` with its ID and `tabIndex` -1. An element with
 * `data-focus` in the row takes the focus in place of the row.
 */
import { useEffect, useRef, type FocusEvent } from "react";

export function useRowFocus<T extends HTMLElement>() {
  const box = useRef<T>(null);
  const held = useRef<{
    element: Element;
    row: string | undefined;
    order: (string | undefined)[];
  } | null>(null);

  useEffect(() => {
    const root = box.current;
    if (!root) return;
    const rows = () => [...root.querySelectorAll<HTMLElement>("[data-row]")];
    const observer = new MutationObserver(() => {
      const last = held.current;
      if (!last) return;
      if (root.contains(last.element)) {
        last.order = rows().map((r) => r.dataset.row);
        return;
      }
      held.current = null;
      if (document.activeElement !== document.body) return;
      const now = new Map(rows().map((r) => [r.dataset.row, r]));
      const same = now.get(last.row);
      const next = last.order
        .slice(last.order.indexOf(last.row) + 1)
        .find((id) => now.has(id));
      const target =
        same?.querySelector<HTMLElement>("[data-focus]") ??
        same ??
        now.get(next) ??
        root.closest("aside")?.querySelector<HTMLElement>("h2");
      target?.focus();
    });
    observer.observe(root, { childList: true, subtree: true });
    return () => {
      observer.disconnect();
    };
  }, []);

  return {
    ref: box,
    onFocus: (e: FocusEvent) => {
      const row = e.target.closest<HTMLElement>("[data-row]");
      held.current = row && {
        element: e.target,
        row: row.dataset.row,
        order: [
          ...(box.current?.querySelectorAll<HTMLElement>("[data-row]") ?? []),
        ].map((r) => r.dataset.row),
      };
    },
    // The focus went to another place, and the element is still there.
    onBlur: (e: FocusEvent) => {
      if (e.target.isConnected) held.current = null;
    },
  };
}
