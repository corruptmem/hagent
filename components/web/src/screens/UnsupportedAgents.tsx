import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import { keys, unsupportedAgentsQuery } from "../api/queries";
import type { UnsupportedAgent } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { Dialog, StatusChip } from "../components/ui";
import { UNSUPPORTED_TEXT as TEXT } from "../help";

/**
 * The stored agents that the app cannot run (TASK-292.23): the ones of a
 * removed kind, and the ones whose definition does not load. Each holds its
 * name and its skills until the operator deletes it. The section shows only
 * when there is one.
 */
export function UnsupportedAgents() {
  const client = useQueryClient();
  const agents = useQuery(unsupportedAgentsQuery()).data ?? [];
  const [deleting, setDeleting] = useState<UnsupportedAgent | null>(null);
  const refresh = () => client.invalidateQueries({ queryKey: keys.agents });
  const restore = useMutation({
    mutationFn: (a: UnsupportedAgent) =>
      api.restoreAgent(a.id, a.restore_version ?? 0, a.version),
    onSettled: refresh,
  });
  const remove = useMutation({
    mutationFn: (a: UnsupportedAgent) => api.deleteAgent(a.id, a.version),
    onSettled: refresh,
  });
  // Another session can restore or delete the agent while the question is open.
  // The question is about the row that the person saw.
  if (
    deleting &&
    !agents.some((a) => a.id === deleting.id && a.version === deleting.version)
  ) {
    setDeleting(null);
  }
  if (agents.length === 0) return null;
  return (
    <section className="agents-unsupported" aria-labelledby="unsupported-title">
      <h2 id="unsupported-title">{TEXT.title}</h2>
      <p className="muted">{TEXT.hint}</p>
      <ErrorMessage error={restore.error ?? (deleting ? null : remove.error)} />
      <ul aria-labelledby="unsupported-title">
        {agents.map((a) => (
          <li key={a.id}>
            <div>
              <strong>{a.name}</strong> <StatusChip>{a.kind}</StatusChip>
              <p className="muted">{a.problem}</p>
            </div>
            <span className="actions">
              <a
                className="button small"
                href={api.exportAgentUrl(a.id)}
                download
                aria-label={TEXT.exportLabel(a.name)}
              >
                {TEXT.export}
              </a>
              {a.restore_version === null ? null : (
                <button
                  type="button"
                  className="small"
                  disabled={restore.isPending}
                  aria-label={TEXT.restoreLabel(a.restore_version, a.name)}
                  onClick={() => {
                    restore.mutate(a);
                  }}
                >
                  {TEXT.restore(a.restore_version)}
                </button>
              )}
              <button
                type="button"
                className="small"
                aria-label={TEXT.deleteLabel(a.name)}
                onClick={() => {
                  remove.reset();
                  setDeleting(a);
                }}
              >
                {TEXT.delete}
              </button>
            </span>
          </li>
        ))}
      </ul>
      {deleting ? (
        <Dialog
          label="Delete agent"
          onClose={() => {
            setDeleting(null);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setDeleting(null);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className="danger"
                disabled={remove.isPending}
                onClick={() => {
                  remove.mutate(deleting);
                }}
              >
                Delete agent
              </button>
            </>
          }
        >
          <p>
            Delete <strong>{deleting.name}</strong>? {TEXT.deleteText}
          </p>
          <ErrorMessage error={remove.error} />
        </Dialog>
      ) : null}
    </section>
  );
}
