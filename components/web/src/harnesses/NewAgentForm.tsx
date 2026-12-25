import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useState, type ReactNode } from "react";
import { ApiError, api } from "../api/client";
import { defaultsQuery, keys } from "../api/queries";
import type { Agent, AgentDefinition, AgentKind } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { Loading } from "../components/ui";
import { issuePath } from "../definition";
import { DEFINITION_FIELDS, NEW_AGENT_TEXT } from "../help";
import "../screens/definition/definition.css";

/**
 * The frame of the creation screen of a harness (TASK-105, TASK-208.3,
 * TASK-231.3): a card with the name, the fields of the harness
 * (`children`), Cancel and Create agent, and an optional `aside` beside
 * the card (below it on a phone). The definition is the defaults with the
 * name, the kind and the `fields` of the harness. The frame knows no
 * kind: each harness gives its own fields. A harness with its own create
 * route gives `submit` (TASK-210.30).
 */
export function NewAgentForm({
  kind,
  fields,
  aside,
  children,
  createLabel = NEW_AGENT_TEXT.create,
  submit = api.createAgent,
  blocked = false,
  namePlaceholder = NEW_AGENT_TEXT.namePlaceholder,
  pendingText,
}: {
  kind: AgentKind;
  /** The definition fields that the harness sets from its controls. It
   * gets the defaults, for a field that changes part of an object. */
  fields: (defaults: AgentDefinition) => Partial<AgentDefinition>;
  /** A box beside the form, for example the brief guide. */
  aside?: ReactNode;
  children?: ReactNode;
  /** The text of the create button. */
  createLabel?: string;
  /** Creates the agent from the definition. */
  submit?: (definition: AgentDefinition) => Promise<Agent>;
  /** True while a field of the harness is not ready: Create is off. */
  blocked?: boolean;
  namePlaceholder?: string;
  /** What a long create does now. */
  pendingText?: string;
}) {
  const defaults = useQuery(defaultsQuery());
  const client = useQueryClient();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const create = useMutation({
    mutationFn: () => {
      if (!defaults.data) throw new Error("The defaults did not load.");
      const base = defaults.data.definition;
      return submit({
        ...base,
        name: name.trim(),
        kind,
        ...fields(base),
      });
    },
    onSuccess: async (agent) => {
      client.setQueryData(keys.agent(agent.id), agent);
      await client.invalidateQueries({ queryKey: keys.agents });
      await navigate({
        to: "/agents/$agentId",
        params: { agentId: agent.id },
      });
    },
  });
  if (defaults.error) return <ErrorMessage error={defaults.error} />;
  if (!defaults.data) return <Loading />;
  const issues = create.error instanceof ApiError ? create.error.issues : [];
  return (
    <div className="new-agent-layout">
      <form
        className="card new-agent"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          create.mutate();
        }}
      >
        <label>
          <span className="new-agent-label">
            {DEFINITION_FIELDS.name?.label ?? "Name"}
          </span>
          <input
            type="text"
            data-path="name"
            placeholder={namePlaceholder}
            value={name}
            onChange={(e) => {
              setName(e.target.value);
            }}
          />
        </label>
        {children}
        <div className="new-agent-actions">
          <Link to="/agents" className="button">
            {NEW_AGENT_TEXT.cancel}
          </Link>
          <button
            type="submit"
            className="primary"
            disabled={!name.trim() || blocked || create.isPending}
            aria-busy={create.isPending}
          >
            {createLabel}
          </button>
        </div>
        {create.isPending && pendingText ? (
          <p className="new-agent-hint" role="status">
            {pendingText}
          </p>
        ) : null}
        {issues.length ? (
          <div className="error-box" role="alert">
            {issues.map((issue, i) => (
              <p key={i}>
                <code>{issuePath(issue) || "(definition)"}</code>: {issue.msg}
              </p>
            ))}
          </div>
        ) : (
          <ErrorMessage error={create.error} />
        )}
      </form>
      {aside}
    </div>
  );
}
