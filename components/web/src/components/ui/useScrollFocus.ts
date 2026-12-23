import { useEffect, type RefObject } from "react";

/**
 * Make `ref` focusable while its content overflows, so that a keyboard
 * user can scroll it (WCAG 2.1.1). A box that does not scroll gets no
 * extra tab stop.
 */
export function useScrollFocus(ref: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const box = ref.current;
    if (!box) return;
    const check = () => {
      const scrolls =
        box.scrollWidth > box.clientWidth + 1 ||
        box.scrollHeight > box.clientHeight + 1;
      if (scrolls) box.tabIndex = 0;
      else box.removeAttribute("tabindex");
    };
    check();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(check);
    observer.observe(box);
    for (const child of box.children) observer.observe(child);
    return () => {
      observer.disconnect();
    };
  }, [ref]);
}
