import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import { keys, managedOutputsQuery } from "../api/queries";
import type { ManagedOutput } from "../api/types";
import { PIPELINE_TEXT } from "../help";
import { EmptyState, ErrorMessage, Loading, TableWrap } from "../components/ui";
import { when } from "./inspect/format";

function valueText(output: ManagedOutput): string {
  if (output.value_at === null) return "no value yet";
  if (output.value === null) return "unknown";
  if (typeof output.value === "boolean") return output.value ? "on" : "off";
  const unit = output.spec.unit;
  return typeof unit === "string"
    ? `${String(output.value)} ${unit}`
    : String(output.value);
}

/**
 * The managed outputs of one agent (task-64): the HA entities that the
 * agent defines itself. The user can delete one; HA then removes its entity.
 */
export function ManagedOutputs({ agentId }: { agentId: string }) {
  const client = useQueryClient();
  const outputs = useQuery(managedOutputsQuery(agentId));
  const [confirm, setConfirm] = useState<string | null>(null);
  const remove = useMutation({
    mutationFn: (key: string) => api.deleteManagedOutput(agentId, key),
    onSuccess: async () => {
      setConfirm(null);
      await client.invalidateQueries({ queryKey: keys.agentOutputs(agentId) });
    },
  });
  if (outputs.error) return <ErrorMessage error={outputs.error} />;
  if (!outputs.data) return <Loading />;
  const items = outputs.data.items;
  return (
    <>
      <p className="muted">{PIPELINE_TEXT.outputsNote}</p>
      <ErrorMessage error={remove.error} />
      {items.length === 0 ? (
        <EmptyState>{PIPELINE_TEXT.noOutputs}</EmptyState>
      ) : (
        <TableWrap>
          <table className="data" aria-label={PIPELINE_TEXT.outputs}>
            <thead>
              <tr>
                <th>Key</th>
                <th>Name</th>
                <th>Platform</th>
                <th>Value</th>
                <th>Changed</th>
                <th>Confirmed</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {items.map((o) => (
                <tr key={o.id}>
                  <td>
                    <code>{o.key}</code>
                  </td>
                  <td>{o.name}</td>
                  <td>{o.platform}</td>
                  <td>{valueText(o)}</td>
                  <td>{o.value_at ? when(o.value_at) : "never"}</td>
                  <td>{o.last_confirmed ? when(o.last_confirmed) : "never"}</td>
                  <td>
                    {confirm === o.key ? (
                      <>
                        <button
                          type="button"
                          className="danger"
                          disabled={remove.isPending}
                          onClick={() => {
                            remove.mutate(o.key);
                          }}
                        >
                          Delete {o.key}
                        </button>{" "}
                        <button
                          type="button"
                          disabled={remove.isPending}
                          onClick={() => {
                            setConfirm(null);
                          }}
                        >
                          Keep
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        onClick={() => {
                          setConfirm(o.key);
                        }}
                      >
                        Delete
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </>
  );
}
