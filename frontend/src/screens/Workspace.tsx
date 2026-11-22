import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/client";
import { agentQuery, keys, workspaceQuery } from "../api/queries";
import type { WorkspaceEntry } from "../api/types";
import { Explain, ExplainedHeader } from "../components/Explain";
import { formatBytes, formatTime } from "../components/format";
import { Intro } from "../components/helpText";
import {
  Dialog,
  EmptyState,
  ErrorMessage,
  Loading,
  TableWrap,
} from "../components/ui";
import { NOTES } from "../help";

/** What the confirmation dialog deletes: one entry, or every entry. */
type Pending = { kind: "file"; path: string } | { kind: "clear" } | null;

/**
 * The analysis workspace of one agent (task-35): its files with size and
 * time, the used space and the quota. An admin deletes one entry or
 * clears the whole workspace.
 */
export function Workspace({ agentId }: { agentId: string }) {
  const client = useQueryClient();
  const agent = useQuery(agentQuery(agentId));
  const listing = useQuery(workspaceQuery(agentId));
  const [pending, setPending] = useState<Pending>(null);
  const remove = useMutation({
    mutationFn: async (p: NonNullable<Pending>): Promise<void> => {
      if (p.kind === "clear") await api.clearWorkspace(agentId);
      else await api.deleteWorkspaceFile(agentId, p.path);
    },
    onSuccess: async () => {
      setPending(null);
      await client.invalidateQueries({ queryKey: keys.workspace(agentId) });
    },
  });
  const ask = (next: Pending) => {
    remove.reset();
    setPending(next);
  };
  const data = listing.data;
  return (
    <section>
      <Intro id="workspace" />
      {agent.data && !agent.data.definition.tools.workspace ? (
        <p className="warning-box" role="note">
          {NOTES.workspaceOff}
        </p>
      ) : null}
      {listing.isPending ? <Loading /> : null}
      <ErrorMessage error={listing.error} />
      {data ? (
        <>
          <div className="toolbar">
            <p>
              In use: {formatBytes(data.used_bytes)} of {data.quota_mb} MiB (
              {data.quota_source === "definition"
                ? "quota of the definition"
                : "default quota of the settings"}
              ) <Explain term="workspace.quota" />
            </p>
            <button
              type="button"
              className="danger"
              disabled={data.files.length === 0}
              onClick={() => {
                ask({ kind: "clear" });
              }}
            >
              Clear workspace
            </button>
          </div>
          {data.files.length === 0 ? (
            <EmptyState>The workspace is empty.</EmptyState>
          ) : (
            <Entries
              files={data.files}
              onDelete={(path) => {
                ask({ kind: "file", path });
              }}
            />
          )}
          {data.truncated ? (
            <p className="help">
              The list shows {data.files.length} of {data.count} entries.
            </p>
          ) : null}
        </>
      ) : null}
      {pending ? (
        <Dialog
          label={pending.kind === "clear" ? "Clear workspace" : "Delete entry"}
          onClose={() => {
            setPending(null);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setPending(null);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className="danger"
                disabled={remove.isPending}
                aria-busy={remove.isPending}
                onClick={() => {
                  remove.mutate(pending);
                }}
              >
                {pending.kind === "clear" ? "Clear" : "Delete"}
              </button>
            </>
          }
        >
          <p>
            {pending.kind === "clear"
              ? NOTES.workspaceClear
              : NOTES.workspaceDelete(pending.path)}
          </p>
          <ErrorMessage error={remove.error} />
        </Dialog>
      ) : null}
    </section>
  );
}

function Entries({
  files,
  onDelete,
}: {
  files: WorkspaceEntry[];
  onDelete: (path: string) => void;
}) {
  return (
    <TableWrap>
      <table className="data" aria-label="Workspace files">
        <thead>
          <tr>
            <th>Path</th>
            <ExplainedHeader label="Kind" term="workspace.kind" />
            <th>Size</th>
            <th>Changed</th>
            <th>
              <span className="visually-hidden">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {files.map((f) => (
            <tr key={f.path}>
              <td>
                <code>{f.path}</code>
              </td>
              <td>{f.kind}</td>
              <td>{f.kind === "file" ? formatBytes(f.size) : ""}</td>
              <td>{formatTime(f.modified)}</td>
              <td>
                <button
                  type="button"
                  className="danger"
                  aria-label={`Delete ${f.path}`}
                  onClick={() => {
                    onDelete(f.path);
                  }}
                >
                  Delete
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </TableWrap>
  );
}
