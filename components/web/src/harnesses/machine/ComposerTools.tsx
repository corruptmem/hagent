/**
 * The tools of the composer of the machine chat (TASK-210.22): the file
 * button, the options that the agent declared, the chat model and the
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
import { agentQuery } from "../../api/queries";
import { usageTodayQuery } from "../../api/usage";
import { BudgetBar } from "../../components/BudgetBar";
import { used } from "../../components/budget";
import { formatBytes } from "../../components/format";
import { Icon } from "../../components/ui";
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
}

const MENU_WIDTH = 260;
const EDGE = 12;

function menuPlace(button: HTMLElement): MenuPlace {
  const box = button.getBoundingClientRect();
  const width = Math.min(MENU_WIDTH, window.innerWidth - 2 * EDGE);
  return {
    bottom: Math.max(EDGE, window.innerHeight - box.top + 6),
    left: Math.max(EDGE, Math.min(box.left, window.innerWidth - width - EDGE)),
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
  const current =
    option.choices.find((c) => c.value === value) ?? option.choices[0];

  useEffect(() => {
    if (!open) return;
    const outside = (e: MouseEvent) => {
      const target = e.target as Node;
      if (!menu.current?.contains(target) && !button.current?.contains(target))
        setPlace(null);
    };
    const away = () => {
      setPlace(null);
    };
    document.addEventListener("mousedown", outside);
    window.addEventListener("resize", away);
    // The checked choice takes the focus, as in a native list.
    menu.current
      ?.querySelector<HTMLElement>("[aria-checked=true]")
      ?.focus({ preventScroll: true });
    return () => {
      document.removeEventListener("mousedown", outside);
      window.removeEventListener("resize", away);
    };
  }, [open]);

  const close = () => {
    setPlace(null);
    button.current?.focus();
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
    const at = items.indexOf(document.activeElement as HTMLElement);
    const next =
      e.key === "ArrowDown"
        ? (at + 1) % items.length
        : e.key === "ArrowUp"
          ? (at - 1 + items.length) % items.length
          : e.key === "Home"
            ? 0
            : e.key === "End"
              ? items.length - 1
              : null;
    if (next === null) return;
    e.preventDefault();
    items[next]?.focus();
  };

  const name = `${option.label}: ${current?.label ?? value}`;
  return (
    <>
      <button
        ref={button}
        type="button"
        className="machine-option machine-option-menu"
        aria-label={name}
        title={name}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => {
          setPlace(open || !button.current ? null : menuPlace(button.current));
        }}
        onKeyDown={(e) => {
          if (open || (e.key !== "ArrowDown" && e.key !== "ArrowUp")) return;
          e.preventDefault();
          if (button.current) setPlace(menuPlace(button.current));
        }}
      >
        <span className="machine-option-label">{option.label}</span>
        <span className="machine-option-value">{current?.label ?? value}</span>
        <Icon name="down" size={12} />
      </button>
      {place
        ? createPortal(
            <div
              ref={menu}
              id={menuId}
              role="menu"
              aria-label={option.label}
              className="menu-popover machine-option-popover"
              style={{ bottom: place.bottom, left: place.left }}
              onKeyDown={onKey}
            >
              {option.choices.map((c) => (
                <button
                  key={c.value}
                  type="button"
                  role="menuitemradio"
                  aria-checked={c.value === current?.value}
                  className="menu-item"
                  onClick={() => {
                    onPick(c.value);
                    close();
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
            </div>,
            document.body,
          )
        : null}
    </>
  );
}

/** The chat model of the agent. It opens the panel that changes it. */
export function ModelButton({ agentId }: { agentId: string }) {
  const nav = useMachineNav();
  const agent = useQuery(agentQuery(agentId));
  const chat = agent.data?.definition.models.chat;
  if (!chat) return null;
  return (
    <button
      type="button"
      className="ghost model-chip"
      aria-label={`Chat model: ${chat.model}`}
      title={`${chat.provider} / ${chat.model}`}
      onClick={() => {
        nav.open("permissions");
      }}
    >
      <span className="model-chip-name">{chat.model.split("/").at(-1)}</span>
    </button>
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
