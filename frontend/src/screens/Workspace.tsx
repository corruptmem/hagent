import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { Fragment, useState } from "react";
import { api } from "../api/client";
import { agentQuery, keys, workspaceFolderQuery } from "../api/queries";
import type {
  SortOrder,
  WorkspaceFolder,
  WorkspaceFolderEntry,
  WorkspaceSort,
} from "../api/types";
import { Explain } from "../components/Explain";
import { formatBytes } from "../components/format";
import { Intro } from "../components/helpText";
import {
  Dialog,
  EmptyState,
  ErrorMessage,
  Loading,
  TableWrap,
} from "../components/ui";
import { NOTES } from "../help";
import { FolderTree } from "./workspace/FolderTree";
import {
  RESULT_DIR,
  ancestors,
  dayKey,
  dayLabel,
  isInside,
  isTurnFolder,
  parentOf,
  partLabel,
  readableTime,
  turnLabel,
} from "./workspace/paths";
import { Preview } from "./workspace/Preview";

/** What the confirmation dialog deletes: one entry, or every entry. */
type Pending = { kind: "file"; path: string } | { kind: "clear" } | null;

/** The place of the explorer: the open folder and the selected file. */
export interface WorkspacePlace {
  path: string;
  file: string | null;
}

interface SortState {
  sort: WorkspaceSort;
  order: SortOrder;
}

/** The tool-results folder lists the newest turn first. */
function defaultSort(path: string): SortState {
  return path === RESULT_DIR
    ? { sort: "modified", order: "desc" }
    : { sort: "name", order: "asc" };
}

/**
 * The analysis workspace of one agent as a file explorer (task-45): a
 * folder tree, the open folder as a sortable table with pages, the
 * breadcrumbs, a quota bar and a preview of the selected file. The route
 * keeps the folder and the file in the URL search (`path`, `file`).
 */
export function Workspace({
  agentId,
  path,
  file,
  onOpen,
}: {
  agentId: string;
  path: string;
  file: string | null;
  onOpen: (place: WorkspacePlace) => void;
}) {
  const client = useQueryClient();
  const agent = useQuery(agentQuery(agentId));
  const [chosen, setChosen] = useState<(SortState & { path: string }) | null>(
    null,
  );
  const sort = chosen?.path === path ? chosen : defaultSort(path);
  const folder = useInfiniteQuery(
    workspaceFolderQuery(agentId, path, sort.sort, sort.order),
  );
  // A tree node is open when the person opened it, or when it holds the
  // open folder and the person did not close it.
  const [toggled, setToggled] = useState<ReadonlyMap<string, boolean>>(
    new Map(),
  );
  const expanded = new Set<string>();
  for (const p of ancestors(path))
    if (toggled.get(p) !== false) expanded.add(p);
  for (const [p, isOpen] of toggled) if (isOpen) expanded.add(p);

  const [pending, setPending] = useState<Pending>(null);
  const remove = useMutation({
    mutationFn: async (p: NonNullable<Pending>): Promise<void> => {
      if (p.kind === "clear") await api.clearWorkspace(agentId);
      else await api.deleteWorkspaceFile(agentId, p.path);
    },
    onSuccess: async (_data, p) => {
      setPending(null);
      if (p.kind === "clear") {
        if (path || file) onOpen({ path: "", file: null });
      } else if (isInside(path, p.path)) {
        onOpen({ path: parentOf(p.path), file: null });
      } else if (file && isInside(file, p.path)) {
        onOpen({ path, file: null });
      }
      await client.invalidateQueries({ queryKey: keys.workspace(agentId) });
    },
  });
  const pin = useMutation({
    mutationFn: async (entry: WorkspaceFolderEntry) => {
      if (entry.pinned) await api.unpinWorkspacePath(agentId, entry.path);
      else await api.pinWorkspacePath(agentId, entry.path);
    },
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: keys.workspace(agentId) });
    },
  });
  const ask = (next: Pending) => {
    remove.reset();
    setPending(next);
  };
  const open = (next: string) => {
    onOpen({ path: next, file: null });
  };
  const pages = folder.data?.pages;
  const head = pages?.[0];
  const entries = pages?.flatMap((p) => p.entries) ?? [];

  return (
    <section className="ws">
      <Intro id="workspace" />
      {agent.data && !agent.data.definition.tools.workspace ? (
        <p className="warning-box" role="note">
          {NOTES.workspaceOff}
        </p>
      ) : null}
      {head ? (
        <Quota
          data={head}
          onClear={() => {
            ask({ kind: "clear" });
          }}
        />
      ) : null}
      <Breadcrumbs path={path} onOpen={open} />
      <div className={file ? "ws-explorer ws-has-preview" : "ws-explorer"}>
        <FolderTree
          agentId={agentId}
          current={path}
          expanded={expanded}
          onToggle={(p) => {
            const next = new Map(toggled);
            next.set(p, !expanded.has(p));
            setToggled(next);
          }}
          onOpen={open}
        />
        <div className="ws-main">
          {folder.isPending ? <Loading /> : null}
          <ErrorMessage error={folder.error} />
          {head && entries.length === 0 ? (
            <EmptyState>
              {path ? NOTES.workspaceEmptyFolder : "The workspace is empty."}
            </EmptyState>
          ) : null}
          {head && entries.length > 0 ? (
            <>
              <Entries
                path={path}
                entries={entries}
                sort={sort}
                selected={file}
                onSort={(column) => {
                  const order: SortOrder =
                    column === sort.sort
                      ? sort.order === "asc"
                        ? "desc"
                        : "asc"
                      : column === "name"
                        ? "asc"
                        : "desc";
                  setChosen({ path, sort: column, order });
                }}
                onOpen={(entry) => {
                  if (entry.kind === "dir") open(entry.path);
                  else onOpen({ path, file: entry.path });
                }}
                onDelete={(p) => {
                  ask({ kind: "file", path: p });
                }}
                onPin={(entry) => {
                  pin.mutate(entry);
                }}
              />
              <ErrorMessage error={pin.error} />
              {head.listing_truncated ? (
                <p className="warning-box" role="note">
                  {NOTES.workspaceListingCapped(head.count.toLocaleString())}
                </p>
              ) : null}
              {head.totals_truncated ? (
                <p className="help">{NOTES.workspaceTotalsPartial}</p>
              ) : null}
              {folder.hasNextPage ? (
                <div className="ws-more">
                  <p className="help">
                    {NOTES.workspaceShown(`${entries.length} of ${head.count}`)}
                  </p>
                  <button
                    type="button"
                    disabled={folder.isFetchingNextPage}
                    aria-busy={folder.isFetchingNextPage}
                    onClick={() => void folder.fetchNextPage()}
                  >
                    Load more
                  </button>
                </div>
              ) : null}
            </>
          ) : null}
        </div>
        {file ? (
          <Preview
            key={file}
            agentId={agentId}
            path={file}
            onDelete={(p) => {
              ask({ kind: "file", path: p });
            }}
            onClose={() => {
              onOpen({ path, file: null });
            }}
          />
        ) : (
          <p className="help ws-no-file">{NOTES.workspaceNoFile}</p>
        )}
      </div>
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

function Quota({
  data,
  onClear,
}: {
  data: WorkspaceFolder;
  onClear: () => void;
}) {
  const share =
    data.quota_bytes > 0
      ? Math.min(100, (data.used_bytes / data.quota_bytes) * 100)
      : 0;
  const level = share >= 90 ? "high" : share >= 75 ? "mid" : "low";
  return (
    <div className="toolbar ws-quota">
      <div className="ws-quota-text">
        <div
          className="ws-quota-bar"
          role="meter"
          aria-label="Workspace use"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(share)}
          aria-valuetext={`${formatBytes(data.used_bytes)} of ${data.quota_mb} MiB`}
        >
          <span className={level} style={{ width: `${share}%` }} />
        </div>
        <p>
          In use: {formatBytes(data.used_bytes)} of {data.quota_mb} MiB (
          {data.quota_source === "definition"
            ? "quota of the definition"
            : "default quota of the settings"}
          ) <Explain term="workspace.quota" />
          {data.used_partial ? (
            <span className="ws-quota-partial">
              {" "}
              {NOTES.workspaceUsagePartial}
            </span>
          ) : null}
          <span className="ws-quota-entries">
            {data.workspace_entries.toLocaleString()} of{" "}
            {data.max_entries.toLocaleString()} entries{" "}
            <Explain term="workspace.entries" />
          </span>
        </p>
      </div>
      <button
        type="button"
        className="danger"
        disabled={data.workspace_entries === 0}
        onClick={onClear}
      >
        Clear workspace
      </button>
    </div>
  );
}

function Breadcrumbs({
  path,
  onOpen,
}: {
  path: string;
  onOpen: (path: string) => void;
}) {
  const parts = ["", ...ancestors(path)];
  return (
    <nav className="ws-crumbs" aria-label="Breadcrumbs">
      <ol>
        {parts.map((p) => (
          <li key={p || "/"}>
            {p === path ? (
              <span aria-current="page">{p ? partLabel(p) : "Workspace"}</span>
            ) : (
              <button
                type="button"
                className="link"
                onClick={() => {
                  onOpen(p);
                }}
              >
                {p ? partLabel(p) : "Workspace"}
              </button>
            )}
          </li>
        ))}
      </ol>
    </nav>
  );
}

const COLUMNS: { id: WorkspaceSort; label: string }[] = [
  { id: "name", label: "Name" },
  { id: "size", label: "Size" },
  { id: "modified", label: "Modified" },
  { id: "last_used", label: "Last used" },
];

function Entries({
  path,
  entries,
  sort,
  selected,
  onSort,
  onOpen,
  onDelete,
  onPin,
}: {
  path: string;
  entries: WorkspaceFolderEntry[];
  sort: SortState;
  selected: string | null;
  onSort: (column: WorkspaceSort) => void;
  onOpen: (entry: WorkspaceFolderEntry) => void;
  onDelete: (path: string) => void;
  onPin: (entry: WorkspaceFolderEntry) => void;
}) {
  const turns = path === RESULT_DIR;
  // The tool-results folder groups its turns by day when it sorts by time.
  const byDay = turns && sort.sort === "modified";
  return (
    <TableWrap>
      <table className="data ws-table" aria-label="Folder contents">
        <thead>
          <tr>
            {COLUMNS.map((c) => (
              <th
                key={c.id}
                aria-sort={
                  sort.sort === c.id
                    ? sort.order === "asc"
                      ? "ascending"
                      : "descending"
                    : undefined
                }
              >
                <button
                  type="button"
                  className="link"
                  onClick={() => {
                    onSort(c.id);
                  }}
                >
                  {c.label}
                  <span aria-hidden="true">
                    {sort.sort === c.id
                      ? sort.order === "asc"
                        ? " ▲"
                        : " ▼"
                      : ""}
                  </span>
                </button>
                {c.id === "size" ? <Explain term="workspace.size" /> : null}
                {c.id === "last_used" ? (
                  <Explain term="workspace.last_used" />
                ) : null}
                {c.id === "name" && turns ? (
                  <Explain term="workspace.turns" />
                ) : null}
              </th>
            ))}
            <th>
              <span className="visually-hidden">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {entries.map((entry, index) => {
            const header =
              byDay &&
              (index === 0 ||
                dayKey(entry.modified) !==
                  dayKey(entries[index - 1]?.modified ?? ""));
            return (
              <Fragment key={`${index}:${entry.path}`}>
                {header ? (
                  <tr className="ws-day">
                    <th colSpan={5} scope="colgroup">
                      {dayLabel(entry.modified)}
                    </th>
                  </tr>
                ) : null}
                <Row
                  entry={entry}
                  selected={selected === entry.path}
                  onOpen={onOpen}
                  onDelete={onDelete}
                  onPin={onPin}
                />
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </TableWrap>
  );
}

function Row({
  entry,
  selected,
  onOpen,
  onDelete,
  onPin,
}: {
  entry: WorkspaceFolderEntry;
  selected: boolean;
  onOpen: (entry: WorkspaceFolderEntry) => void;
  onDelete: (path: string) => void;
  onPin: (entry: WorkspaceFolderEntry) => void;
}) {
  // Entries under keep/ are always pinned: no pin action for them.
  const kept = entry.path === "keep" || entry.path.startsWith("keep/");
  const canPin =
    entry.addressable &&
    !kept &&
    (entry.kind === "dir" || entry.kind === "file");
  const turn = entry.kind === "dir" && isTurnFolder(entry.path);
  const canOpen =
    entry.addressable && (entry.kind === "dir" || entry.kind === "file");
  const label = turn ? turnLabel(entry.name) : entry.name;
  return (
    <tr className={selected ? "selected" : undefined}>
      <td className="ws-name">
        {canOpen ? (
          <button
            type="button"
            className={`link ws-${entry.kind}`}
            title={entry.path}
            aria-label={
              entry.kind === "dir"
                ? `Open ${entry.path}`
                : `Preview ${entry.path}`
            }
            onClick={() => {
              onOpen(entry);
            }}
          >
            {label}
            {entry.kind === "dir" ? "/" : ""}
          </button>
        ) : (
          <span>
            {entry.name} <span className="badge">{entry.kind}</span>
          </span>
        )}
        {turn ? <code className="ws-turn-id">{entry.name}</code> : null}
        {entry.pinned ? <span className="badge">pinned</span> : null}
        {entry.addressable ? null : (
          <small className="help">
            {NOTES.workspaceNotAddressable(entry.name)}
          </small>
        )}
      </td>
      <td className="ws-size">
        {entry.kind === "dir"
          ? `${formatBytes(entry.total_bytes ?? 0)} · ${(entry.entries ?? 0).toLocaleString()} ${entry.entries === 1 ? "entry" : "entries"}`
          : entry.kind === "file"
            ? formatBytes(entry.size)
            : ""}
      </td>
      <td className="ws-time">{readableTime(entry.modified)}</td>
      <td className="ws-time">
        {entry.last_used ? readableTime(entry.last_used) : ""}
      </td>
      <td className="ws-actions">
        {canPin ? (
          <button
            type="button"
            aria-label={`${entry.pinned ? "Unpin" : "Pin"} ${entry.path}`}
            onClick={() => {
              onPin(entry);
            }}
          >
            {entry.pinned ? "Unpin" : "Pin"}
          </button>
        ) : null}
        <button
          type="button"
          className="danger"
          disabled={!entry.addressable}
          aria-label={`Delete ${entry.path}`}
          onClick={() => {
            onDelete(entry.path);
          }}
        >
          Delete
        </button>
      </td>
    </tr>
  );
}
