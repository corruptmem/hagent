/**
 * The tools of the composer of the machine chat (TASK-210.22): the file
 * button, the options that the agent declared and the
 * budget of today. TASK-210.41 made a choice a menu with hints and the
 * budget a percent.
 */
import { useQuery } from "@tanstack/react-query";
import {
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import type {
  MachineFile,
  MachineOption,
  OptionValues,
} from "../../api/machineChat";
import { usageTodayQuery } from "../../api/usage";
import { BudgetBar } from "../../components/BudgetBar";
import { used } from "../../components/budget";
import { formatBytes } from "../../components/format";
import { Icon, PHONE_QUERY, useMediaQuery } from "../../components/ui";
import { formatAmount, formatLimit, formatPercent } from "./amounts";
import { PathIcon } from "./PathIcon";
import { useMachineNav } from "./nav";

/** The most files of one message (docs/api.md). */
export const MAX_FILES = 10;

export function AttachButton({
  busy,
  disabled,
  onFiles,
}: {
  busy: boolean;
  disabled: boolean;
  onFiles: (files: File[]) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
      <button
        type="button"
        className="ghost icon-only composer-attach"
        aria-label="Attach files"
        title="Attach files"
        disabled={disabled || busy}
        aria-busy={busy}
        onClick={() => {
          input.current?.click();
        }}
      >
        <PathIcon path="M20 11l-8.5 8.5a5 5 0 0 1-7-7L13 4a3.3 3.3 0 0 1 4.7 4.7L9.4 17a1.7 1.7 0 0 1-2.4-2.4L14.5 7" />
      </button>
      <input
        ref={input}
        type="file"
        multiple
        hidden
        data-testid="attach-input"
        onChange={(e) => {
          const files = [...(e.target.files ?? [])];
          // The same file can come again.
          e.target.value = "";
          if (files.length > 0) onFiles(files);
        }}
      />
    </>
  );
}

/** The files of the next message. */
export function FileChips({
  files,
  onRemove,
}: {
  files: MachineFile[];
  onRemove: (id: string) => void;
}) {
  if (files.length === 0) return null;
  return (
    <ul className="machine-files" aria-label="Files of the message">
      {files.map((f) => (
        <li key={f.id}>
          <Icon name="file" size={14} />
          <span className="machine-file-name">{f.name}</span>
          <span className="meta">{formatBytes(f.size)}</span>
          <button
            type="button"
            className="ghost icon-only"
            aria-label={`Remove ${f.name}`}
            onClick={() => {
              onRemove(f.id);
            }}
          >
            <Icon name="cross" size={12} />
          </button>
        </li>
      ))}
    </ul>
  );
}

/** The controls that the agent declared. The labels and the hints are
 * agent text: they show as plain text. */
export function OptionControls({
  options,
  values,
  onChange,
}: {
  options: MachineOption[];
  values: OptionValues;
  onChange: (values: OptionValues) => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const more = useMoreAtEnd(box);
  if (options.length === 0) return null;
  const controls = options.map((o) => {
    const value = values[o.key] ?? o.default;
    return o.type === "toggle" ? (
      <button
        key={o.key}
        type="button"
        role="switch"
        aria-checked={value === true}
        className="machine-option"
        onClick={() => {
          onChange({ ...values, [o.key]: value !== true });
        }}
      >
        {o.label}
      </button>
    ) : (
      <OptionMenu
        key={o.key}
        option={o}
        value={String(value)}
        onPick={(picked) => {
          onChange({ ...values, [o.key]: picked });
        }}
      />
    );
  });
  return (
    <div
      ref={box}
      className="machine-options"
      data-more={more ? "true" : undefined}
    >
      {controls}
    </div>
  );
}

/**
 * True when the box has more content past its right edge. At phone width
 * the options scroll sideways in their part of the composer row; a fade at
 * the edge then shows that more options follow.
 */
function useMoreAtEnd(box: RefObject<HTMLDivElement | null>): boolean {
  const [more, setMore] = useState(false);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const check = () => {
      setMore(el.scrollLeft + el.clientWidth < el.scrollWidth - 1);
    };
    check();
    el.addEventListener("scroll", check, { passive: true });
    // jsdom has no ResizeObserver.
    const watch =
      typeof ResizeObserver === "undefined" ? null : new ResizeObserver(check);
    watch?.observe(el);
    return () => {
      el.removeEventListener("scroll", check);
      watch?.disconnect();
    };
  });
  return more;
}

type ChoiceOption = Extract<MachineOption, { type: "choice" }>;

/** The place of the menu: above the button, in the window. */
interface MenuPlace {
  bottom: number;
  left: number;
  width: number;
  maxHeight: number;
}

const MENU_WIDTH = 260;
/** A list of models: the price stands on one line. */
const LIST_WIDTH = 340;
const MENU_HEIGHT = 520;
const EDGE = 12;
const GAP = 6;
/** With more choices, the menu has a search. */
const SEARCH_FROM = 9;
/** The composer moves after the on-screen keyboard opened. */
const KEYBOARD_MS = 150;

function menuPlace(button: HTMLElement, long: boolean): MenuPlace {
  const box = button.getBoundingClientRect();
  const width = Math.min(
    long ? LIST_WIDTH : MENU_WIDTH,
    window.innerWidth - 2 * EDGE,
  );
  return {
    bottom: Math.max(EDGE, window.innerHeight - box.top + GAP),
    left: Math.max(EDGE, Math.min(box.left, window.innerWidth - width - EDGE)),
    width,
    // At least two rows, also in a very low window.
    maxHeight: Math.min(MENU_HEIGHT, Math.max(120, box.top - GAP - EDGE)),
  };
}

/**
 * A choice option: a menu button with the label and the value ("Model
 * Fast"). The menu lists the choices with their hints (TASK-210.41). It is
 * in a portal on the body, so that the scroll row of the options and the
 * blurred composer box do not cut it.
 */
function OptionMenu({
  option,
  value,
  onPick,
}: {
  option: ChoiceOption;
  value: string;
  onPick: (value: string) => void;
}) {
  const [place, setPlace] = useState<MenuPlace | null>(null);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const open = place !== null;
  // A long list, for example of models, has a search.
  const long = option.choices.length >= SEARCH_FROM;
  const [query, setQuery] = useState("");
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const found = option.choices.filter((c) => {
    const text = `${c.label} ${c.value} ${c.hint ?? ""}`.toLowerCase();
    return words.every((w) => text.includes(w));
  });
  // On a phone the focus in the search would open the keyboard at once.
  const phone = useMediaQuery(PHONE_QUERY);
  const show = () => {
    setQuery("");
    if (button.current) setPlace(menuPlace(button.current, long));
  };
  const current =
    option.choices.find((c) => c.value === value) ?? option.choices[0];

  useEffect(() => {
    if (!open) return;
    const outside = (e: MouseEvent) => {
      const target = e.target as Node;
      if (!menu.current?.contains(target) && !button.current?.contains(target))
        setPlace(null);
    };
    // The keyboard of a phone changes the size, so the menu follows its button.
    let later = 0;
    const move = () => {
      const again = () => {
        if (button.current) setPlace(menuPlace(button.current, long));
      };
      again();
      window.clearTimeout(later);
      later = window.setTimeout(again, KEYBOARD_MS);
    };
    document.addEventListener("mousedown", outside);
    window.addEventListener("resize", move);
    window.visualViewport?.addEventListener("resize", move);
    // The checked choice takes the focus, as in a native list.
    const checked = menu.current?.querySelector<HTMLElement>(
      "[aria-checked=true]",
    );
    const search = menu.current?.querySelector<HTMLElement>("input");
    if (search && !phone) search.focus({ preventScroll: true });
    else checked?.focus({ preventScroll: true });
    if (long) checked?.scrollIntoView({ block: "nearest" });
    return () => {
      window.clearTimeout(later);
      document.removeEventListener("mousedown", outside);
      window.removeEventListener("resize", move);
      window.visualViewport?.removeEventListener("resize", move);
    };
    // Only at the opening: a later run would take the focus from the search.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const close = () => {
    setPlace(null);
    button.current?.focus();
  };
  const pick = (picked: string) => {
    onPick(picked);
    close();
  };

  const onKey = (e: KeyboardEvent) => {
    if (e.key === "Escape") {
      e.preventDefault();
      // The panel of the chat must not close too.
      e.stopPropagation();
      close();
      return;
    }
    if (e.key === "Tab") {
      setPlace(null);
      return;
    }
    const items = [
      ...(menu.current?.querySelectorAll<HTMLElement>("[role=menuitemradio]") ??
        []),
    ];
    const typing = e.target instanceof HTMLInputElement;
    if (typing && e.key === "Enter") {
      // The message box must not send.
      e.preventDefault();
      if (query && found[0]) pick(found[0].value);
      return;
    }
    if (items.length === 0 || (typing && /^(Home|End)$/.test(e.key))) return;
    const at = items.indexOf(document.activeElement as HTMLElement);
    const next =
      e.key === "ArrowDown"
        ? (at + 1) % items.length
        : e.key === "ArrowUp"
          ? (Math.max(at, 0) - 1 + items.length) % items.length
          : e.key === "Home"
            ? 0
            : e.key === "End"
              ? items.length - 1
              : null;
    if (next === null) return;
    e.preventDefault();
    items[next]?.focus();
  };

  const label = current?.label ?? value;
  const name = `${option.label}: ${label}`;
  const defaultName =
    current?.value === "default"
      ? /^Default \((.+)\)$/.exec(label)?.[1]
      : undefined;
  return (
    <>
      <button
        ref={button}
        type="button"
        className="machine-option machine-option-menu"
        aria-label={name}
        title={name}
        aria-haspopup={long ? "dialog" : "menu"}
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => {
          if (open) setPlace(null);
          else show();
        }}
        onKeyDown={(e) => {
          if (open || (e.key !== "ArrowDown" && e.key !== "ArrowUp")) return;
          e.preventDefault();
          show();
        }}
      >
        <span className="machine-option-label">
          {defaultName ? "Default" : option.label}
        </span>
        <span className="machine-option-value">{defaultName ?? label}</span>
        <Icon name="down" size={12} />
      </button>
      {place
        ? createPortal(
            <div
              ref={menu}
              id={menuId}
              role={long ? "dialog" : undefined}
              aria-label={long ? option.label : undefined}
              className="menu-popover machine-option-popover"
              style={place}
              onKeyDown={onKey}
            >
              {long ? (
                <input
                  type="search"
                  className="machine-option-search"
                  aria-label={`Search ${option.label}`}
                  placeholder="Search"
                  autoComplete="off"
                  value={query}
                  onChange={(e) => {
                    setQuery(e.target.value);
                  }}
                />
              ) : null}
              <div
                role="menu"
                aria-label={option.label}
                className="machine-option-list"
              >
                {(long ? found : option.choices).map((c) => (
                  <button
                    key={c.value}
                    type="button"
                    role="menuitemradio"
                    aria-checked={c.value === current?.value}
                    className="menu-item"
                    onClick={() => {
                      pick(c.value);
                    }}
                  >
                    <span className="menu-item-main">
                      <span className="menu-item-name">{c.label}</span>
                      {c.hint ? (
                        <span className="menu-item-sub">{c.hint}</span>
                      ) : null}
                    </span>
                    {c.value === current?.value ? (
                      <Icon name="check" size={14} />
                    ) : null}
                  </button>
                ))}
              </div>
              {long && found.length === 0 ? (
                <p className="machine-option-none" role="status">
                  Nothing found.
                </p>
              ) : null}
            </div>,
            document.body,
          )
        : null}
    </>
  );
}

/** The spend of today as a percent of the budget. The tooltip has the
 * amount (TASK-210.41). It opens the budget panel. */
export function BudgetMeter({ agentId }: { agentId: string }) {
  const nav = useMachineNav();
  const b = useQuery(usageTodayQuery(agentId)).data?.agent;
  if (!b) return null;
  const spent = used(b);
  const amount = `${formatAmount(spent)} of ${formatLimit(b.budget_usd)} USD today`;
  // A budget of 0 refuses each call: the bar is full.
  const percent =
    b.budget_usd > 0 ? formatPercent(spent / b.budget_usd) : "100%";
  return (
    <button
      type="button"
      className="ghost machine-budget"
      aria-label={`Budget: ${percent} used, ${amount}`}
      title={amount}
      onClick={() => {
        nav.open("budget");
      }}
    >
      <BudgetBar b={b} />
      <span className="machine-budget-text" aria-hidden="true">
        {percent}
      </span>
    </button>
  );
}
