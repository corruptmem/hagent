import { Link } from "@tanstack/react-router";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { Icon } from "../components/ui/Icon";
import { newAgentHarness, useHarnesses } from "./descriptors";

/**
 * The New agent split button (TASK-208.3). The main part opens the
 * creation screen of the default harness, or of the first available
 * harness when the default one is unavailable. The menu lists the other
 * harnesses. An unavailable harness shows disabled, with its reason.
 */
export function NewAgentButton() {
  const list = useHarnesses();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const menuId = useId();
  const main = newAgentHarness(list.data);
  const others = (list.data?.harnesses ?? []).filter((h) => h !== main);

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => {
      if (root.current && !root.current.contains(e.target as Node))
        setOpen(false);
    };
    document.addEventListener("mousedown", close);
    root.current?.querySelector<HTMLElement>("[role=menuitem]")?.focus();
    return () => {
      document.removeEventListener("mousedown", close);
    };
  }, [open]);

  const onKey = (e: KeyboardEvent) => {
    if (!open) return;
    if (e.key === "Escape") {
      setOpen(false);
      toggle.current?.focus();
      return;
    }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const items = Array.from(
      root.current?.querySelectorAll<HTMLElement>("[role=menuitem]") ?? [],
    );
    const at = items.indexOf(document.activeElement as HTMLElement);
    const next =
      e.key === "ArrowDown"
        ? (at + 1) % items.length
        : (at - 1 + items.length) % items.length;
    items[next]?.focus();
  };

  return (
    <div className="split-button" ref={root} onKeyDown={onKey}>
      {main ? (
        <Link
          to="/agents/new/$kind"
          params={{ kind: main.kind }}
          className="button primary split-main"
          title={`New ${main.title} agent`}
        >
          New agent
        </Link>
      ) : (
        <button type="button" className="primary split-main" disabled>
          New agent
        </button>
      )}
      {others.length ? (
        <button
          ref={toggle}
          type="button"
          className="primary split-toggle"
          aria-label="Other agent kinds"
          aria-haspopup="menu"
          aria-expanded={open}
          aria-controls={open ? menuId : undefined}
          onClick={() => {
            setOpen(!open);
          }}
        >
          <Icon name="updown" size={14} />
        </button>
      ) : null}
      {open ? (
        <div
          className="menu-popover split-menu"
          role="menu"
          id={menuId}
          aria-label="Other agent kinds"
        >
          {others.map((h) =>
            h.available ? (
              <Link
                key={h.kind}
                to="/agents/new/$kind"
                params={{ kind: h.kind }}
                role="menuitem"
                className="menu-item"
                onClick={() => {
                  setOpen(false);
                }}
              >
                <span className="menu-item-main">
                  <span className="menu-item-name">New {h.title} agent</span>
                </span>
              </Link>
            ) : (
              <div
                key={h.kind}
                role="menuitem"
                aria-disabled="true"
                tabIndex={-1}
                className="menu-item disabled"
              >
                <span className="menu-item-main">
                  <span className="menu-item-name">New {h.title} agent</span>
                  <span className="menu-item-sub">{h.unavailable_reason}</span>
                </span>
              </div>
            ),
          )}
        </div>
      ) : null}
    </div>
  );
}
