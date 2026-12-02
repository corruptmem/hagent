import { useQuery } from "@tanstack/react-query";
import { Intro } from "../../components/helpText";
import { Link, Outlet } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { agentsQuery } from "../../api/queries";
import { CodeBlock, PageHeader, Tabs } from "../../components/ui";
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

/** A link to an invocation trace. */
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
    <Link to="/inspect/invocations/$invocationId" params={{ invocationId }}>
      {children}
    </Link>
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
  const scoped = useScopedAgent();
  return scoped ? (
    <Link to="/agents/$agentId/rules/$ruleId" params={{ agentId, ruleId }}>
      {children}
    </Link>
  ) : (
    <Link to="/inspect/rules/$agentId/$ruleId" params={{ agentId, ruleId }}>
      {children}
    </Link>
  );
}

/** A link to an approval request. */
export function ApprovalLink({
  approvalId,
  children,
}: {
  approvalId: string;
  children: ReactNode;
}) {
  const agentId = useScopedAgent();
  return agentId ? (
    <Link
      to="/agents/$agentId/approvals/$approvalId"
      params={{ agentId, approvalId }}
    >
      {children}
    </Link>
  ) : (
    <Link to="/inspect/approvals/$approvalId" params={{ approvalId }}>
      {children}
    </Link>
  );
}

/** A link back to a list screen, in the agent view or the inspect area. */
export function InspectListLink({
  tab,
  children,
}: {
  tab: InspectTab;
  children: ReactNode;
}) {
  const agentId = useScopedAgent();
  return agentId ? (
    <Link to={`/agents/$agentId/${tab}`} params={{ agentId }}>
      {children}
    </Link>
  ) : (
    <Link to={`/inspect/${tab}`}>{children}</Link>
  );
}

/**
 * The name of an agent. In the inspect area, the name links to the same
 * tab in the agent view. An agent that does not exist (deleted, or no
 * agent) shows only its text.
 */
export function AgentLink({
  agentId,
  tab,
}: {
  agentId: string | null;
  tab: InspectTab;
}) {
  const scoped = useScopedAgent();
  const agents = useQuery(agentsQuery());
  const agent =
    agentId === null ? undefined : agents.data?.find((a) => a.id === agentId);
  const text = agentId === null ? "none" : (agent?.name ?? agentId.slice(0, 8));
  return scoped || !agent ? (
    <>{text}</>
  ) : (
    <Link to={`/agents/$agentId/${tab}`} params={{ agentId: agent.id }}>
      {text}
    </Link>
  );
}

/** The frame of the inspect area, with its tabs (design section 7.2). */
export function InspectShell() {
  const tab = { activeProps: { className: "active" } };
  return (
    <section>
      <PageHeader title="Inspect" />
      <Intro id="inspect" />
      <Tabs label="Inspect">
        <Link to="/inspect/invocations" {...tab}>
          Invocations
        </Link>
        <Link to="/inspect/rules" {...tab}>
          Rules
        </Link>
        <Link to="/inspect/schedules" {...tab}>
          Schedules
        </Link>
        <Link to="/inspect/permissions" {...tab}>
          Permissions
        </Link>
        <Link to="/inspect/changes" {...tab}>
          Changes to HA
        </Link>
        <Link to="/inspect/cost" {...tab}>
          Cost
        </Link>
        <Link to="/inspect/approvals" {...tab}>
          Approvals
        </Link>
      </Tabs>
      <Outlet />
    </section>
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
