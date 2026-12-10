/**
 * The harness descriptors of the app (TASK-208.3, ADR 2026-12-08 "Host
 * several agent harnesses behind one surface"). A shared component asks a
 * descriptor for a feature, a tab, a command or a definition field. It
 * never compares the kind of an agent with a kind name: only the
 * components in the folder of one harness (`src/harnesses/<kind>/`) know
 * their own kind. `src/kindChecks.test.ts` enforces the rule.
 */
import { useQuery } from "@tanstack/react-query";
import { harnessesQuery } from "../api/queries";
import type { AgentKind, HarnessDescriptor, HarnessList } from "../api/types";
import { useAgentKind } from "../api/prefetch";

/** The descriptor of `kind` in `list`, or undefined. */
export function findHarness(
  list: HarnessList | undefined,
  kind: AgentKind | undefined,
): HarnessDescriptor | undefined {
  if (!list || kind === undefined) return undefined;
  return list.harnesses.find((h) => h.kind === kind);
}

/** The feature of a harness whose agents have knowledge stores
 * (TASK-231.6). */
export const KNOWLEDGE_STORES = "knowledge_stores";

/** True when the harness has the feature, for example "conversation". */
export function hasFeature(
  harness: HarnessDescriptor | undefined,
  feature: string,
): boolean {
  return harness?.features.includes(feature) ?? false;
}

/** True when the harness has the chat command, for example "goal". */
export function hasCommand(
  harness: HarnessDescriptor | undefined,
  command: string,
): boolean {
  return harness?.commands.includes(command) ?? false;
}

/** True when the harness has the screen `tab` below the Code tab. */
export function hasTab(
  harness: HarnessDescriptor | undefined,
  tab: string,
): boolean {
  return harness?.tabs.includes(tab) ?? false;
}

/** True when the kind takes the harness field `path`, for example
 * "operator_instructions". */
export function takesField(
  harness: HarnessDescriptor | undefined,
  path: string,
): boolean {
  return harness?.definition_fields.includes(path) ?? false;
}

/** True when `path` is `prefix` or a field below it. */
export function under(path: string, prefix: string): boolean {
  return path === prefix || path.startsWith(`${prefix}.`);
}

/**
 * True when the definition view shows the field at `path` for an agent of
 * the harness: not a harness field of another harness, and either in the
 * whitelist of the harness (`shown_fields`, exact paths, TASK-210.13) or,
 * without a whitelist, not a common field that the harness does not read.
 */
export function showsField(
  harness: HarnessDescriptor | undefined,
  path: string,
): boolean {
  if (!harness) return true;
  if (harness.other_fields.some((p) => under(path, p))) return false;
  if (harness.shown_fields) return harness.shown_fields.includes(path);
  return !harness.hidden_fields.some((p) => under(path, p));
}

/**
 * The harnesses in the order of the New agent button: the lowest
 * `new_agent_order` first. A tie keeps the order of the list.
 */
export function newAgentOrder(
  list: HarnessList | undefined,
): HarnessDescriptor[] {
  return [...(list?.harnesses ?? [])].sort(
    (a, b) => a.new_agent_order - b.new_agent_order,
  );
}

/**
 * The harness that the main part of the New agent button makes: the
 * available harness with the lowest `new_agent_order`. So when the default
 * harness is unavailable, the button falls back to the next one in that
 * order. Undefined when no harness is available.
 */
export function newAgentHarness(
  list: HarnessList | undefined,
): HarnessDescriptor | undefined {
  return newAgentOrder(list).find((h) => h.available);
}

/**
 * The harnesses in the order of the Create agent menu and the kind switch
 * of the creation screen (TASK-231.2): the default harness first (the
 * harness of the main part of the button), then the others in the order
 * of `new_agent_order`.
 */
export function newAgentMenu(
  list: HarnessList | undefined,
): HarnessDescriptor[] {
  const main = newAgentHarness(list);
  const rest = newAgentOrder(list).filter((h) => h !== main);
  return main ? [main, ...rest] : rest;
}

/** The name of a new agent of the harness, for example "New code agent". */
export function newAgentName(harness: HarnessDescriptor): string {
  return `New ${harness.title.toLowerCase()} agent`;
}

/** The harness descriptors of the app. */
export function useHarnesses() {
  return useQuery(harnessesQuery());
}

/** The harnesses whose agents have knowledge stores. */
export function useStoreHarnesses(): HarnessDescriptor[] {
  const list = useHarnesses();
  return (list.data?.harnesses ?? []).filter((h) =>
    hasFeature(h, KNOWLEDGE_STORES),
  );
}

/** The descriptor of `kind`, once the descriptors loaded. */
export function useHarness(
  kind: AgentKind | undefined,
): HarnessDescriptor | undefined {
  const list = useHarnesses();
  return findHarness(list.data, kind);
}

/**
 * The descriptor of the harness of an agent. It uses the known kind
 * (`useAgentKind`), so a screen can show its view before the agent
 * request ends. `settled` is true when the screen knows all that it can:
 * the agent request and the descriptors request ended. `error` is the
 * error of the descriptors request when no copy of the descriptors exists:
 * the screen cannot pick its view, so it shows the error.
 */
export function useAgentHarness(agentId: string): {
  harness: HarnessDescriptor | undefined;
  kind: AgentKind | undefined;
  settled: boolean;
  error: Error | null;
} {
  const { kind, settled } = useAgentKind(agentId);
  const list = useHarnesses();
  const harness = findHarness(list.data, kind);
  return {
    harness,
    kind,
    settled: harness !== undefined || (settled && !list.isPending),
    error: list.data ? null : list.error,
  };
}
