import { Link, Navigate } from "@tanstack/react-router";
import { createElement, Suspense } from "react";
import type { HarnessList } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { Icon, Loading, PageHeader, PagePending } from "../components/ui";
import { AGENTS_TEXT, NEW_AGENT_TEXT } from "../help";
import {
  findHarness,
  newAgentHarness,
  newAgentMenu,
  newAgentName,
  useHarnesses,
} from "./descriptors";
import { newAgentIntro, newAgentScreen } from "./registry";

/** `/agents/new`: the creation screen of the harness of the main part of
 * the Create agent button. */
export function NewDefaultAgent() {
  const list = useHarnesses();
  if (list.error) return <ErrorMessage error={list.error} />;
  if (!list.data) return <Loading />;
  const main = newAgentHarness(list.data);
  if (!main)
    return (
      <section>
        <PageHeader title="New agent" />
        <p className="warning-box" role="status">
          {AGENTS_TEXT.noKind}
        </p>
      </section>
    );
  return (
    <Navigate to="/agents/new/$kind" params={{ kind: main.kind }} replace />
  );
}

/**
 * The kind switch of the creation screen (TASK-231.3): a link to the
 * creation screen of each harness, in the order of the Create agent menu.
 * The screen of an unavailable harness shows its reason.
 */
function KindSwitch({ list, kind }: { list: HarnessList; kind: string }) {
  const harnesses = newAgentMenu(list);
  if (harnesses.length < 2) return null;
  return (
    <nav className="segmented kind-switch" aria-label={NEW_AGENT_TEXT.kind}>
      {harnesses.map((h) => (
        <Link
          key={h.kind}
          to="/agents/new/$kind"
          params={{ kind: h.kind }}
          replace
          className="segmented-link"
          aria-current={h.kind === kind ? "page" : undefined}
          title={h.available ? undefined : (h.unavailable_reason ?? undefined)}
        >
          {h.title}
        </Link>
      ))}
    </nav>
  );
}

/**
 * `/agents/new/<kind>`: the creation screen of one harness (TASK-208.3,
 * TASK-231.3): a link back to the agents, the title, the description line
 * of the harness, the kind switch, and the form of the harness. Each
 * harness has its own form in its own folder (`registry.ts`).
 */
export function NewAgentScreen({ kind }: { kind: string }) {
  const list = useHarnesses();
  if (list.error) return <ErrorMessage error={list.error} />;
  if (!list.data) return <Loading />;
  const harness = findHarness(list.data, kind);
  const screen = newAgentScreen(kind);
  const intro = newAgentIntro(kind);
  const body = !harness ? (
    <p className="warning-box" role="status">
      No harness has this kind.
    </p>
  ) : !harness.available ? (
    <p className="warning-box" role="status">
      {harness.unavailable_reason}
    </p>
  ) : !screen ? (
    <p className="warning-box" role="status">
      This kind has no creation screen.
    </p>
  ) : (
    <Suspense fallback={<PagePending />}>
      {createElement(screen, { kind })}
    </Suspense>
  );
  return (
    <section className="new-agent-screen">
      <Link to="/agents" className="back-link">
        <Icon name="chevron" size={14} />
        {NEW_AGENT_TEXT.back}
      </Link>
      <div className="new-agent-head">
        <div className="new-agent-title">
          <h1>{harness ? newAgentName(harness) : "New agent"}</h1>
          {intro ? <p>{intro}</p> : null}
        </div>
        <KindSwitch list={list.data} kind={kind} />
      </div>
      {body}
    </section>
  );
}
