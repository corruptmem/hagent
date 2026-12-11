import { useQuery } from "@tanstack/react-query";
import {
  Link,
  Outlet,
  useLocation,
  useNavigate,
  useParams,
} from "@tanstack/react-router";
import {
  Suspense,
  createElement,
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import { agentQuery, agentsQuery, costQuery } from "../api/queries";
import type { AgentSummary } from "../api/types";
import { Icon, Logo } from "../components/ui";
import { useChangeEvents } from "../events";
import { StatusPill } from "./health/StatusPill";
import { formatUsd } from "./inspect/format";
import { InspectAgentScope } from "./inspect/common";
import { agentMode, initials, MODE_WORD } from "./agentMode";
import { tabPanelsOf, topBarPart } from "../harnesses/registry";
import {
  findHarness,
  useAgentHarness,
  useHarnesses,
} from "../harnesses/descriptors";

/**
 * The page frame (TASK-161): one top bar and the page. The bar holds the
 * logo, the agent drop-down, the tabs of the agent (Chat, Code, Report),
 * the status pill (TASK-231.1) and the settings gear. There is no sidebar.
 * A page that is not an agent page shows only the logo at the left
 * (TASK-231.10).
 * The pill also shows the state of the change-event socket: Connecting or
 * Offline.
 */
export function Shell() {
  useChangeEvents();
  const pathname = useLocation({ select: (l) => l.pathname });
  const chat = /\/agents\/[^/]+\/chat\/?$/.test(pathname);
  return (
    <div className="shell">
      <TopBar />
      <main className={chat ? "main-chat" : undefined}>
        <div className={chat ? undefined : "content"}>
          <Outlet />
        </div>
      </main>
    </div>
  );
}

function TopBar() {
  const params: Record<string, unknown> = useParams({ strict: false });
  const raw = params.agentId;
  const agentId = typeof raw === "string" && raw !== "new" ? raw : null;
  return (
    <header className="topbar">
      <div className="topbar-start">
        <Link to="/agents" className="brand" aria-label="hagent: all agents">
          <Logo />
        </Link>
        {agentId ? <AgentMenu agentId={agentId} /> : null}
      </div>
      {agentId ? <AgentTabs agentId={agentId} /> : <span />}
      <div className="topbar-end">
        {agentId ? <HarnessPart agentId={agentId} /> : null}
        <StatusPill />
        <Link
          to="/settings"
          className="ghost icon-only"
          aria-label="Settings"
          title="Settings"
        >
          <Icon name="settings" size={20} />
        </Link>
      </div>
    </header>
  );
}

/** The part of the harness of the agent in the top bar (TASK-210.22). */
function HarnessPart({ agentId }: { agentId: string }) {
  const { harness } = useAgentHarness(agentId);
  const part = topBarPart(harness?.kind);
  return part ? (
    <Suspense fallback={null}>
      {createElement(part, { key: agentId, agentId })}
    </Suspense>
  ) : null;
}

/** The tabs of one agent. A harness with `tabPanels` has none: its chat
 * panels take their place (TASK-231.10). */
function AgentTabs({ agentId }: { agentId: string }) {
  const tab = { activeProps: { className: "active" } };
  const { kind, settled } = useAgentHarness(agentId);
  if (tabPanelsOf(kind) || (kind === undefined && !settled)) return <span />;
  return (
    <nav className="agent-tabs" aria-label="Agent">
      <Link to="/agents/$agentId/chat" params={{ agentId }} {...tab}>
        Chat
      </Link>
      <Link to="/agents/$agentId/code" params={{ agentId }} {...tab}>
        Code
      </Link>
      <Link to="/agents/$agentId/report" params={{ agentId }} {...tab}>
        Report
      </Link>
    </nav>
  );
}

/** The agent drop-down: the agents with their mode and today's cost. */
function AgentMenu({ agentId }: { agentId: string }) {
  const [open, setOpen] = useState(false);
  const menuId = useId();
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const navigate = useNavigate();
  const agents = useQuery(agentsQuery());
  const harnesses = useHarnesses();
  const current = useQuery(agentQuery(agentId));
  const cost = useQuery({ ...costQuery(1, ""), enabled: open });
  const today = new Map(
    (cost.data?.by_agent ?? []).map((row) => [row.agent_id, row.cost_usd]),
  );
  const list: AgentSummary[] = agents.data ?? [];
  const summary = list.find((a) => a.id === agentId);
  const name = current.data?.name ?? summary?.name ?? "Agent";
  const mode = current.data
    ? agentMode({
        enabled: current.data.enabled,
        mode: current.data.definition.mode,
      })
    : summary
      ? agentMode(summary)
      : null;
  // An agent of an unavailable harness cannot run: the pill says so, the
  // same as its line in the menu (TASK-208.3).
  const currentHarness = findHarness(
    harnesses.data,
    current.data?.definition.kind ?? summary?.kind,
  );
  const unavailable = currentHarness ? !currentHarness.available : false;

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => {
      if (root.current && !root.current.contains(e.target as Node))
        setOpen(false);
    };
    document.addEventListener("mousedown", close);
    // Move the focus to the current agent, else the first item.
    const first =
      root.current?.querySelector<HTMLElement>(
        "[role=menuitem][aria-current=page]",
      ) ?? root.current?.querySelector<HTMLElement>("[role=menuitem]");
    first?.focus();
    return () => {
      document.removeEventListener("mousedown", close);
    };
  }, [open]);

  const onKey = (e: KeyboardEvent) => {
    if (!open) return;
    if (e.key === "Escape") {
      setOpen(false);
      button.current?.focus();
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

  const close = () => {
    setOpen(false);
  };

  return (
    <div className="agent-menu" ref={root} onKeyDown={onKey}>
      <button
        ref={button}
        type="button"
        className="ghost agent-menu-button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => {
          setOpen(!open);
        }}
      >
        {mode ? (
          <span className={`agent-avatar mode-${mode}`} aria-hidden="true">
            {initials(name)}
          </span>
        ) : null}
        <span className="agent-menu-name">{name}</span>
        {mode ? (
          <span className={`mode-pill mode-${unavailable ? "off" : mode}`}>
            {unavailable ? "Unavailable" : MODE_WORD[mode]}
          </span>
        ) : null}
        <Icon name="updown" size={14} />
      </button>
      {open ? (
        <div
          className="menu-popover"
          role="menu"
          id={menuId}
          aria-label="Agents"
        >
          <div className="menu-heading" aria-hidden="true">
            Agents
          </div>
          {list.map((a) => {
            const m = agentMode(a);
            // The title of the harness of the agent (TASK-208.3).
            const harness = findHarness(harnesses.data, a.kind);
            const kind = harness?.title ?? a.kind ?? "";
            const spent = today.get(a.id);
            return (
              <button
                key={a.id}
                type="button"
                role="menuitem"
                className="menu-item"
                aria-current={a.id === agentId ? "page" : undefined}
                onClick={() => {
                  close();
                  void navigate({
                    to: "/agents/$agentId/chat",
                    params: { agentId: a.id },
                  });
                }}
              >
                <span
                  className={`agent-avatar large mode-${m}`}
                  aria-hidden="true"
                >
                  {initials(a.name)}
                </span>
                <span className="menu-item-main">
                  <span className="menu-item-name">{a.name}</span>
                  <span className="menu-item-sub">
                    {kind ? `${kind} · ` : ""}
                    {harness && !harness.available
                      ? "Unavailable"
                      : MODE_WORD[m]}
                  </span>
                </span>
                {spent != null ? (
                  <span className="meta num" title="Cost today">
                    {formatUsd(spent)}
                  </span>
                ) : null}
              </button>
            );
          })}
          <div className="menu-divider" role="separator" />
          <Link
            to="/agents"
            role="menuitem"
            className="menu-item small"
            onClick={close}
          >
            All agents and pins
          </Link>
          <Link
            to="/agents/new"
            role="menuitem"
            className="menu-item small"
            onClick={close}
          >
            <Icon name="plus" size={14} /> New agent
          </Link>
        </div>
      ) : null}
    </div>
  );
}

/** The frame of one agent: its tabs are in the top bar. */
export function AgentShell() {
  const { agentId } = useParams({ from: "/agents/$agentId" });
  return (
    <InspectAgentScope agentId={agentId}>
      <Unavailable agentId={agentId} />
      <Outlet />
    </InspectAgentScope>
  );
}

/**
 * A note above the screens of an agent whose harness this install cannot
 * run (TASK-208.3). The router refuses each invocation of the agent; the
 * screens still show its history.
 */
function Unavailable({ agentId }: { agentId: string }) {
  const { harness } = useAgentHarness(agentId);
  if (!harness || harness.available) return null;
  return (
    <div className="warning-box agent-unavailable" role="status">
      <p>
        <strong>{harness.title} agents are unavailable.</strong>{" "}
        {harness.unavailable_reason}
      </p>
    </div>
  );
}
