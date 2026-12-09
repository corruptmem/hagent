import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useState, type ReactNode } from "react";
import { ApiError, api } from "../api/client";
import { defaultsQuery, keys } from "../api/queries";
import type { AgentDefinition, AgentKind } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { Intro } from "../components/helpText";
import { Loading } from "../components/ui";
import { issuePath } from "../definition";
import { DEFINITION_FIELDS } from "../help";
import "../screens/definition/definition.css";

/**
 * The frame of the creation screen of a harness (TASK-105, TASK-208.3):
 * the name, the fields of the harness (`children`) and Create agent. The
 * definition is the defaults with the name, the kind and the `fields` of
 * the harness. The frame knows no kind: each harness gives its own
 * fields.
 */
export function NewAgentForm({
  kind,
  fields,
  children,
}: {
  kind: AgentKind;
  /** The definition fields that the harness sets from its controls. */
  fields: () => Partial<AgentDefinition>;
  children?: ReactNode;
}) {
  const defaults = useQuery(defaultsQuery());
  const client = useQueryClient();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const create = useMutation({
    mutationFn: () => {
      if (!defaults.data) throw new Error("The defaults did not load.");
      return api.createAgent({
        ...defaults.data.definition,
        name: name.trim(),
        kind,
        ...fields(),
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
    <form
      className="new-agent"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        create.mutate();
      }}
    >
      <Intro id="newAgent" />
      <label>
        {DEFINITION_FIELDS.name?.label ?? "Name"}
        <input
          type="text"
          data-path="name"
          value={name}
          onChange={(e) => {
            setName(e.target.value);
          }}
        />
      </label>
      {children}
      <div className="toolbar">
        <button
          type="submit"
          className="primary"
          disabled={!name.trim() || create.isPending}
          aria-busy={create.isPending}
        >
          Create agent
        </button>
      </div>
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
  );
}
