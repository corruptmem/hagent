import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { agentsQuery } from "../../api/queries";
import { CodeBlock } from "../../components/ui";
import { InspectAgent, useScopedAgent, type InspectTab } from "./scope";
import { ShowRaw } from "../../components/ShowRaw";

/** Gives the agent of the agent view to the inspect screens below it. */
export function InspectAgentScope({
  agentId,
  children,
}: {
  agentId: string;
  children: ReactNode;
}) {
  return (
    <InspectAgent.Provider value={agentId}>{children}</InspectAgent.Provider>
  );
}

/** A link to an invocation trace. Outside an agent: the text only. */
export function InvocationLink({
  invocationId,
  children,
}: {
  invocationId: string;
  children: ReactNode;
}) {
  const agentId = useScopedAgent();
  return agentId ? (
    <Link
      to="/agents/$agentId/invocations/$invocationId"
      params={{ agentId, invocationId }}
    >
      {children}
    </Link>
  ) : (
    <>{children}</>
  );
}

/** A link to one rule of an agent. */
export function RuleLink({
  agentId,
  ruleId,
  children,
}: {
  agentId: string;
  ruleId: string;
  children: ReactNode;
}) {
  return (
    <Link to="/agents/$agentId/rules/$ruleId" params={{ agentId, ruleId }}>
      {children}
    </Link>
  );
}

/**
 * A link to a list of the agent (TASK-161): the rules, the report, or
 * the triggers view of the chat.
 */
export function InspectListLink({
  tab,
  children,
}: {
  tab: InspectTab;
  children: ReactNode;
}) {
  const agentId = useScopedAgent();
  if (!agentId) return <>{children}</>;
  if (tab === "rules")
    return (
      <Link to="/agents/$agentId/rules" params={{ agentId }}>
        {children}
      </Link>
    );
  if (tab === "report")
    return (
      <Link to="/agents/$agentId/report" params={{ agentId }}>
        {children}
      </Link>
    );
  return (
    <Link
      to="/agents/$agentId/chat"
      params={{ agentId }}
      search={{ view: "triggers" }}
    >
      {children}
    </Link>
  );
}

/** The name of an agent, or "none". */
export function AgentLink({ agentId }: { agentId: string | null }) {
  const agents = useQuery(agentsQuery());
  const agent =
    agentId === null ? undefined : agents.data?.find((a) => a.id === agentId);
  return (
    <>{agentId === null ? "none" : (agent?.name ?? agentId.slice(0, 8))}</>
  );
}

/** A select of the live agents. `allowAll` adds an "All agents" choice. */
export function AgentSelect({
  value,
  onChange,
  allowAll = false,
}: {
  value: string;
  onChange: (id: string) => void;
  allowAll?: boolean;
}) {
  const agents = useQuery(agentsQuery());
  const scoped = useScopedAgent();
  // The agent view fixes the agent, so it has no agent filter.
  if (scoped) return null;
  return (
    <label className="field inline">
      <span>Agent</span>
      <select
        value={value}
        onChange={(e) => {
          onChange(e.target.value);
        }}
      >
        {allowAll ? <option value="">All agents</option> : null}
        {!allowAll && !value ? <option value="">Select an agent</option> : null}
        {(agents.data ?? []).map((a) => (
          <option key={a.id} value={a.id}>
            {a.name}
          </option>
        ))}
      </select>
    </label>
  );
}

/** The script of a python rule action, or null (design section 10.8). */
function pythonScript(spec: unknown): string | null {
  if (typeof spec !== "object" || spec === null) return null;
  const action = (spec as { action?: unknown }).action;
  if (typeof action !== "object" || action === null) return null;
  const { type, script } = action as { type?: unknown; script?: unknown };
  return type === "python" && typeof script === "string" ? script : null;
}

/** The script of a python rule spec, read-only. Nothing for other actions. */
export function RuleScript({ spec, label }: { spec: unknown; label: string }) {
  const script = pythonScript(spec);
  return script === null ? null : (
    <CodeBlock label={label} variant="content">
      {script}
    </CodeBlock>
  );
}

/** JSON data in a readable form, with a "Show raw" toggle (TASK-105). */
export function Json({ value, label }: { value: unknown; label?: string }) {
  return <ShowRaw value={value} label={label} />;
}
