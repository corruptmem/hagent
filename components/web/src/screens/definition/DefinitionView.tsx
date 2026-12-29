import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { keys } from "../../api/queries";
import type {
  Agent,
  AgentDefinition,
  HarnessDescriptor,
} from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Readable, ShowRaw } from "../../components/ShowRaw";
import { getPath } from "../../definition";
import { DEFINITION_FIELDS } from "../../help";
import { useAgentNames } from "../inspect/format";
import { SECTIONS, rowsOf, rowText } from "./rows";
import "./definition.css";

/** The definition of the agent, read-only. */
export function DefinitionRows({
  agent: a,
  harness,
}: {
  agent: Agent;
  harness: HarnessDescriptor | undefined;
}) {
  return (
    <ShowRaw label="Definition" value={a.definition}>
      <Sections definition={a.definition} harness={harness} />
    </ShowRaw>
  );
}

/** The on/off switch of the agent. */
export function OnOff({ agent }: { agent: Agent }) {
  const client = useQueryClient();
  const toggle = useMutation({
    mutationFn: () => api.setEnabled(agent.id, !agent.enabled),
    onSuccess: async (result) => {
      client.setQueryData(keys.agent(agent.id), result);
      await client.invalidateQueries({ queryKey: keys.agents });
    },
  });
  return (
    <>
      <label className="switch definition-switch">
        <input
          type="checkbox"
          aria-label="Agent on"
          checked={agent.enabled}
          disabled={toggle.isPending}
          onChange={() => {
            toggle.mutate();
          }}
        />
        <span aria-hidden="true">{agent.enabled ? "On" : "Off"}</span>
      </label>
      <ErrorMessage error={toggle.error} />
    </>
  );
}

/** The definition in sections of label and value rows. */
function Sections({
  definition: d,
  harness,
}: {
  definition: AgentDefinition;
  harness: HarnessDescriptor | undefined;
}) {
  const agentName = useAgentNames();
  return (
    <div className="definition-sections">
      {SECTIONS.map((section) => {
        const rows = rowsOf(section, harness);
        if (!rows.length) return null;
        return (
          <details
            key={section.id}
            className="definition-section"
            open={section.id === "general"}
          >
            <summary>{section.title}</summary>
            <dl className="definition-rows">
              {rows.map((path) => {
                const entry = Object.hasOwn(DEFINITION_FIELDS, path)
                  ? DEFINITION_FIELDS[path]
                  : undefined;
                const shown = rowText(path, d, agentName);
                return (
                  <div key={path} data-path={path}>
                    <dt title={entry?.help}>
                      {entry?.label || entry?.name || path}
                    </dt>
                    <dd>
                      {shown !== undefined ? (
                        shown
                      ) : (
                        <Readable value={getPath(d, path)} />
                      )}
                    </dd>
                  </div>
                );
              })}
            </dl>
          </details>
        );
      })}
    </div>
  );
}
