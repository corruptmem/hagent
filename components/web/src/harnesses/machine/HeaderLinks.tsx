/**
 * The links that the agent put into the header of its page (TASK-297.5,
 * design-machine section 5.7.9). The agent is not trusted: a label is plain
 * text, and an address of another host shows its host before it opens. The
 * links stand in a dashed frame beside the menu of the agent, away from the
 * controls of hagent, and the name of each link says whose it is (TASK-307).
 * Each page opens in a new tab.
 *
 * A wide window shows a few links in the header. Else they are in a menu.
 */
import { useQuery } from "@tanstack/react-query";
import {
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { headerLinksQuery, type HeaderLink } from "../../api/machineChat";
import { nameText } from "../../components/plainText";
import { useMediaQuery } from "../../components/ui";
import { linkTarget } from "./headerLinkTarget";
import { PathIcon } from "./PathIcon";

/** The icons that an agent can name. No control of hagent uses them. */
const ICONS: Record<string, string> = {
  link: "M10 14a4 4 0 0 0 6 .4l3-3a4 4 0 0 0-5.7-5.7L12 7M14 10a4 4 0 0 0-6-.4l-3 3a4 4 0 0 0 5.7 5.7L12 17",
  book: "M5 4h10a4 4 0 0 1 4 4v12H9a4 4 0 0 1-4-4zM5 16a4 4 0 0 1 4-4h10",
  calendar: "M4 6h16v14H4zM4 10h16M8 3v4M16 3v4",
  camera:
    "M4 7h4l1.5-2h5L16 7h4v12H4zM12 16a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z",
  chart: "M4 4v16h16M8 16v-4M12 16V8M16 16v-6",
  home: "M4 11l8-7 8 7v9h-5v-6H9v6H4z",
  list: "M9 6h11M9 12h11M9 18h11M4 6h.5M4 12h.5M4 18h.5",
  map: "M9 4L4 6v14l5-2 6 2 5-2V4l-5 2zM9 4v14M15 6v14",
  star: "M12 4l2.4 5 5.4.8-3.9 3.8.9 5.4-4.8-2.6L7.2 19l.9-5.4L4.2 9.8 9.6 9z",
};
const OUTSIDE = "M9 5H5v14h14v-4M13 5h6v6M19 5l-8 8";

/** With more links, or in a smaller window, one button opens them all. */
const MAX_INLINE = 3;
const WIDE_QUERY = "(min-width: 1100px)";

function LinkIcon({ link }: { link: HeaderLink }) {
  const path = Object.hasOwn(ICONS, link.icon) ? ICONS[link.icon] : undefined;
  return <PathIcon path={path ?? ICONS.link ?? ""} size={14} />;
}

export default function HeaderLinks({ agentId }: { agentId: string }) {
  const { data } = useQuery(headerLinksQuery(agentId));
  const wide = useMediaQuery(WIDE_QUERY);
  const links = data ?? [];
  if (links.length === 0) return null;
  if (!wide || links.length > MAX_INLINE)
    return (
      <LinkPopover
        links={links}
        label={`Links of the agent: ${String(links.length)}`}
        className="agent-links-menu"
      >
        <PathIcon path={ICONS.link ?? ""} size={16} />
        <span className="agent-links-count" aria-hidden="true">
          {links.length}
        </span>
      </LinkPopover>
    );
  return (
    <div className="agent-links" role="group" aria-label="Links of the agent">
      {links.map((link) => {
        const target = linkTarget(link);
        const label = nameText(link.label, 24);
        const name = `Link of the agent: ${label}`;
        const text = (
          <>
            <LinkIcon link={link} />
            <span className="agent-link-label">{label}</span>
          </>
        );
        return target && target.host === null ? (
          <a
            key={link.key}
            className="agent-link"
            href={target.href}
            target="_blank"
            rel="noopener noreferrer"
            aria-label={name}
            title={`${name}. It opens in a new tab.`}
          >
            {text}
          </a>
        ) : (
          // The step before an outside page, or the cause why a link is off.
          <LinkPopover
            key={link.key}
            links={[link]}
            label={name}
            className={target ? "agent-link" : "agent-link off"}
          >
            {text}
            {target ? <PathIcon path={OUTSIDE} size={12} /> : null}
          </LinkPopover>
        );
      })}
    </div>
  );
}

/** A button that opens the rows of `links`. */
function LinkPopover({
  links,
  label,
  className,
  children,
}: {
  links: HeaderLink[];
  label: string;
  className: string;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const id = useId();
  useEffect(() => {
    if (!open) return;
    const outside = (e: MouseEvent) => {
      if (!root.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", outside);
    root.current?.querySelector<HTMLElement>("[role=menuitem]")?.focus();
    return () => {
      document.removeEventListener("mousedown", outside);
    };
  }, [open]);
  const onKey = (e: KeyboardEvent) => {
    if (!open) return;
    if (e.key === "Escape") {
      e.preventDefault();
      setOpen(false);
      button.current?.focus();
      return;
    }
    if (e.key === "Tab") {
      setOpen(false);
      return;
    }
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const items = [
      ...(root.current?.querySelectorAll<HTMLElement>("[role=menuitem]") ?? []),
    ];
    const at = items.indexOf(document.activeElement as HTMLElement);
    const step = e.key === "ArrowDown" ? 1 : items.length - 1;
    items[(at + step) % items.length]?.focus();
  };
  return (
    <div className="agent-links-wrap" ref={root} onKeyDown={onKey}>
      <button
        ref={button}
        type="button"
        className={className}
        aria-label={label}
        title={label}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={() => {
          setOpen(!open);
        }}
      >
        {children}
      </button>
      {open ? (
        <div
          className="menu-popover agent-links-popover"
          role="menu"
          id={id}
          aria-label="Links of the agent"
        >
          <p className="agent-links-note">The agent made these links.</p>
          {links.map((link) => (
            <LinkRow
              key={link.key}
              link={link}
              onOpen={() => {
                setOpen(false);
              }}
            />
          ))}
        </div>
      ) : null}
    </div>
  );
}

function LinkRow({ link, onOpen }: { link: HeaderLink; onOpen: () => void }) {
  const target = linkTarget(link);
  const text = (sub: ReactNode) => (
    <>
      <LinkIcon link={link} />
      <span className="menu-item-main">
        <span className="menu-item-name">{nameText(link.label, 24)}</span>
        <span className="menu-item-sub">{sub}</span>
      </span>
    </>
  );
  if (!target)
    return (
      <div
        role="menuitem"
        aria-disabled="true"
        tabIndex={-1}
        className="menu-item disabled"
      >
        {text(
          link.port === null
            ? "Off: this address is not valid"
            : "Off: the agent does not serve this page now",
        )}
      </div>
    );
  return (
    <a
      role="menuitem"
      className="menu-item"
      href={target.href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={onOpen}
    >
      {text(
        target.host === null ? (
          "A page of the agent"
        ) : (
          <>
            Opens <strong>{target.host}</strong>
          </>
        ),
      )}
      {target.host === null ? null : <PathIcon path={OUTSIDE} size={14} />}
    </a>
  );
}
