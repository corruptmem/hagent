import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import { ApiError, api } from "../../api/client";
import { defaultsQuery, keys } from "../../api/queries";
import type { AgentKind } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Intro } from "../../components/helpText";
import { Loading } from "../../components/ui";
import { issuePath } from "../../definition";
import { DEFINITION_FIELDS, DEFINITION_OPTIONS } from "../../help";
import "./definition.css";

const KINDS: AgentKind[] = ["code", "pipeline"];

/**
 * The form for a new agent (TASK-105): the name, the kind, and the operator
 * instructions of a code agent or the instructions of a pipeline agent.
 * Each other field takes its default.
 */
export function NewAgent() {
  const defaults = useQuery(defaultsQuery());
  const client = useQueryClient();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [kind, setKind] = useState<AgentKind>("code");
  const [operator, setOperator] = useState("");
  const [instructions, setInstructions] = useState("");
  const create = useMutation({
    mutationFn: () => {
      if (!defaults.data) throw new Error("The defaults did not load.");
      return api.createAgent({
        ...defaults.data.definition,
        name: name.trim(),
        kind,
        ...(kind === "pipeline" && instructions.trim() ? { instructions } : {}),
        operator_instructions:
          kind === "code" && operator.trim() ? operator : null,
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
      <label>
        {DEFINITION_FIELDS.kind?.label ?? "Kind"}
        <select
          data-path="kind"
          value={kind}
          onChange={(e) => {
            setKind(e.target.value as AgentKind);
          }}
        >
          {KINDS.map((k) => (
            <option key={k} value={k}>
              {DEFINITION_OPTIONS.kind[k]}
            </option>
          ))}
        </select>
      </label>
      {kind === "pipeline" ? (
        <label>
          {DEFINITION_FIELDS.instructions?.label ?? "Instructions"}
          <textarea
            data-path="instructions"
            rows={8}
            value={instructions}
            onChange={(e) => {
              setInstructions(e.target.value);
            }}
          />
        </label>
      ) : null}
      {kind === "code" ? (
        <label>
          {DEFINITION_FIELDS.operator_instructions?.label ??
            "Operator instructions"}
          <textarea
            data-path="operator_instructions"
            rows={8}
            value={operator}
            onChange={(e) => {
              setOperator(e.target.value);
            }}
          />
        </label>
      ) : null}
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
