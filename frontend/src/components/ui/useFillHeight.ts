import { useLayoutEffect, useState, type RefObject } from "react";

/**
 * The height that lets the chat panel fill the window below its top. On
 * a small screen, the panel takes most of the window and the page
 * scrolls to show it.
 */
export function useFillHeight(
  ref: RefObject<HTMLElement | null>,
): number | null {
  const [height, setHeight] = useState<number | null>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const update = () => {
      const top = el.getBoundingClientRect().top + window.scrollY;
      const fill = Math.floor(window.innerHeight - top - 16);
      setHeight(
        fill >= 360
          ? fill
          : Math.max(320, Math.floor(window.innerHeight * 0.85)),
      );
    };
    update();
    window.addEventListener("resize", update);
    // Content above the panel (a compaction summary, a warning) can
    // change its top after the first render.
    const above = el.parentElement;
    const observer =
      above && typeof ResizeObserver !== "undefined"
        ? new ResizeObserver(update)
        : null;
    observer?.observe(above as Element);
    return () => {
      window.removeEventListener("resize", update);
      observer?.disconnect();
    };
  }, [ref]);
  return height;
}
