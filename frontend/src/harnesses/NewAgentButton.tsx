import { Link } from "@tanstack/react-router";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { Icon } from "../components/ui/Icon";
import { AGENTS_TEXT } from "../help";
import {
  newAgentHarness,
  newAgentMenu,
  newAgentName,
  useHarnesses,
} from "./descriptors";

/**
 * The Create agent split button (TASK-208.3, TASK-231.2). The main part
 * opens the creation screen of the available harness with the lowest
 * `new_agent_order`. The menu lists every harness: that harness first,
 * with the mark "Default", then the others in that order. An unavailable
 * harness shows disabled, with its reason. With one harness that can run,
 * there is no menu.
 */
export function NewAgentButton() {
  const list = useHarnesses();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const menuId = useId();
  const main = newAgentHarness(list.data);
  const items = newAgentMenu(list.data);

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
    const found = Array.from(
      root.current?.querySelectorAll<HTMLElement>("[role=menuitem]") ?? [],
    );
    const at = found.indexOf(document.activeElement as HTMLElement);
    const next =
      e.key === "ArrowDown"
        ? (at + 1) % found.length
        : (at - 1 + found.length) % found.length;
    found[next]?.focus();
  };

  return (
    <div className="split-button" ref={root} onKeyDown={onKey}>
      {main ? (
        <Link
          to="/agents/new/$kind"
          params={{ kind: main.kind }}
          className="button primary split-main"
          title={newAgentName(main)}
        >
          {AGENTS_TEXT.create}
        </Link>
      ) : (
        <button type="button" className="primary split-main" disabled>
          {AGENTS_TEXT.create}
        </button>
      )}
      {items.length > 1 || (items.length > 0 && !main) ? (
        <button
          ref={toggle}
          type="button"
          className="primary split-toggle"
          aria-label={AGENTS_TEXT.kinds}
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
          aria-label={AGENTS_TEXT.kinds}
        >
          {items.map((h) =>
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
                  <span className="menu-item-name">{newAgentName(h)}</span>
                </span>
                {h === main ? (
                  <span className="badge primary">
                    {AGENTS_TEXT.defaultMark}
                  </span>
                ) : null}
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
                  <span className="menu-item-name">{newAgentName(h)}</span>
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
