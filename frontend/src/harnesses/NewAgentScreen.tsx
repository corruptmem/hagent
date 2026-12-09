import { Navigate } from "@tanstack/react-router";
import { createElement, Suspense } from "react";
import { ErrorMessage } from "../components/ErrorMessage";
import { EmptyState, Loading, PageHeader, PagePending } from "../components/ui";
import { findHarness, newAgentHarness, useHarnesses } from "./descriptors";
import { newAgentScreen } from "./registry";

/** `/agents/new`: the creation screen of the harness of the main part of
 * the New agent button. */
export function NewDefaultAgent() {
  const list = useHarnesses();
  if (list.error) return <ErrorMessage error={list.error} />;
  if (!list.data) return <Loading />;
  const main = newAgentHarness(list.data);
  if (!main)
    return (
      <section>
        <PageHeader title="New agent" />
        <EmptyState>This install can run no agent kind.</EmptyState>
      </section>
    );
  return (
    <Navigate to="/agents/new/$kind" params={{ kind: main.kind }} replace />
  );
}

/**
 * `/agents/new/<kind>`: the creation screen of one harness (TASK-208.3).
 * Each harness has its own screen in its own folder (`registry.ts`).
 */
export function NewAgentScreen({ kind }: { kind: string }) {
  const list = useHarnesses();
  if (list.error) return <ErrorMessage error={list.error} />;
  if (!list.data) return <Loading />;
  const harness = findHarness(list.data, kind);
  const screen = newAgentScreen(kind);
  const body = !harness ? (
    <EmptyState>No harness has this kind.</EmptyState>
  ) : !harness.available ? (
    <EmptyState>{harness.unavailable_reason}</EmptyState>
  ) : !screen ? (
    <EmptyState>This kind has no creation screen.</EmptyState>
  ) : (
    <Suspense fallback={<PagePending />}>
      {createElement(screen, { kind })}
    </Suspense>
  );
  return (
    <section>
      <PageHeader
        title={harness ? `New ${harness.title} agent` : "New agent"}
      />
      {body}
    </section>
  );
}
