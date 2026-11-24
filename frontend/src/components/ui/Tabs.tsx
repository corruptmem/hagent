import { useLocation } from "@tanstack/react-router";
import { useLayoutEffect, useRef, type ReactNode } from "react";

/**
 * A tab bar. The children are router links with `activeProps` that set
 * the `active` class. The bar scrolls sideways at phone width, so the
 * page does not. A shadow at an edge shows that more tabs exist. After
 * each navigation and each change of width, the bar scrolls the active
 * tab into view.
 */
export function Tabs({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  const ref = useRef<HTMLElement>(null);
  const pathname = useLocation({ select: (l) => l.pathname });
  useLayoutEffect(() => {
    const bar = ref.current;
    if (!bar) return;
    const reveal = () => {
      const active = bar.querySelector<HTMLElement>(".active");
      if (!active) return;
      const barBox = bar.getBoundingClientRect();
      const tabBox = active.getBoundingClientRect();
      if (tabBox.left >= barBox.left && tabBox.right <= barBox.right) return;
      // Centre the active tab. Only the bar scrolls, not the page.
      bar.scrollLeft +=
        tabBox.left - barBox.left - (barBox.width - tabBox.width) / 2;
    };
    reveal();
    // A new width (a turned phone, a resized window) can hide the tab again.
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(reveal);
    observer.observe(bar);
    return () => {
      observer.disconnect();
    };
  }, [pathname]);
  return (
    <nav ref={ref} className="tabs scroll-x" aria-label={label}>
      {children}
    </nav>
  );
}

/**
 * A group of tabs in a tab bar, with a small label above it (task-56).
 * The label is also the accessible name of the group.
 */
export function TabGroup({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  return (
    <div className="tab-group" role="group" aria-label={label}>
      <span className="tab-group-label" aria-hidden="true">
        {label}
      </span>
      <div className="tab-group-tabs">{children}</div>
    </div>
  );
}
