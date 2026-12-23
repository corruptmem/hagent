import { useLayoutEffect, useState, type RefObject } from "react";

/**
 * The height of the fixed navigation bar at the bottom of the window
 * (phone width, TASK-106), or 0 when the bar is not fixed.
 */
export function bottomBarHeight(): number {
  const bar = document.querySelector(".sidebar .nav-links");
  if (!bar || getComputedStyle(bar).position !== "fixed") return 0;
  return bar.getBoundingClientRect().height;
}

/** The smallest panel that fills the window, and the one while a person
 * types on a touch device: the on-screen keyboard takes half of the screen. */
const MIN_FILL = 360;
const MIN_FILL_TYPING = 200;

/** True while a text box in `el` has the focus on a touch device. */
function typing(el: HTMLElement): boolean {
  const active = document.activeElement;
  return (
    active instanceof HTMLTextAreaElement &&
    el.contains(active) &&
    window.matchMedia("(hover: none) and (pointer: coarse)").matches
  );
}

/**
 * The height of the window that a person sees. In Safari on a phone, the
 * on-screen keyboard covers the page and only the visual viewport gets
 * smaller. A pinch zoom also makes it smaller: that must not change the
 * layout.
 */
function visibleHeight(): number {
  const view = window.visualViewport;
  return view && Math.abs(view.scale - 1) < 0.01
    ? Math.min(view.height, window.innerHeight)
    : window.innerHeight;
}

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
      const visible = visibleHeight();
      const fill = Math.floor(visible - top - 16 - bottomBarHeight());
      const types = typing(el);
      const fits = fill >= (types ? MIN_FILL_TYPING : MIN_FILL);
      setHeight(
        fits
          ? fill
          : Math.max(320, Math.floor((visible - bottomBarHeight()) * 0.85)),
      );
      // Safari moves the page up to show the focused box, and the top bar
      // goes out of view. The panel fits now, so the page can go back.
      if (fits && types && (window.visualViewport?.offsetTop ?? 0) > 0)
        window.scrollTo(0, 0);
    };
    update();
    window.addEventListener("resize", update);
    window.visualViewport?.addEventListener("resize", update);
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
      window.visualViewport?.removeEventListener("resize", update);
      observer?.disconnect();
    };
  }, [ref]);
  return height;
}
