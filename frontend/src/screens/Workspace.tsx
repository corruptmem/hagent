import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useCallback, useState } from "react";
import { api } from "../api/client";
import { agentQuery, keys, workspaceFolderQuery } from "../api/queries";
import type {
  WorkspaceFolder,
  WorkspaceFolderEntry,
  WorkspaceSort,
} from "../api/types";
import { Explain } from "../components/Explain";
import {
  Breadcrumbs,
  ExplorerLayout,
  FolderPager,
  FolderTable,
  type Column,
  type ExplorerPlace,
} from "../components/explorer/Explorer";
import {
  useFolderSort,
  useTreeState,
  type SortState,
} from "../components/explorer/hooks";
import { FolderTree, type TreeLevel } from "../components/explorer/FolderTree";
import {
  dayKey,
  dayLabel,
  isInside,
  parentOf,
  readableTime,
} from "../components/explorer/paths";
import { formatBytes } from "../components/format";
import { Intro } from "../components/helpText";
import { Dialog, EmptyState, ErrorMessage, Loading } from "../components/ui";
import { NOTES } from "../help";
import {
  RESULT_DIR,
  isTurnFolder,
  partLabel,
  turnLabel,
} from "./workspace/paths";
import { Preview } from "./workspace/Preview";

/** What the confirmation dialog deletes: one entry, or every entry. */
type Pending = { kind: "file"; path: string } | { kind: "clear" } | null;

/** The place of the explorer: the open folder and the selected file. */
export type WorkspacePlace = ExplorerPlace;

/** The tool-results folder lists the newest turn first. */
function defaultSort(path: string): SortState<WorkspaceSort> {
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
  const [sort, chooseSort] = useFolderSort<WorkspaceSort>(
    path,
    defaultSort,
    (column) => column === "name",
  );
  const folder = useInfiniteQuery(
    workspaceFolderQuery(agentId, path, sort.sort, sort.order),
  );
  const tree = useTreeState(path);
  const useLevel = useCallback(
    // eslint-disable-next-line react-hooks/rules-of-hooks -- the tree calls it as a hook
    (p: string) => useWorkspaceLevel(agentId, p),
    [agentId],
  );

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
      <Breadcrumbs
        path={path}
        rootLabel="Workspace"
        labelOf={partLabel}
        onOpen={open}
      />
      <ExplorerLayout
        tree={
          <FolderTree
            rootLabel="Workspace"
            labelOf={partLabel}
            current={path}
            expanded={tree.expanded}
            onToggle={tree.toggle}
            onOpen={open}
            useLevel={useLevel}
          />
        }
        main={
          <>
            {folder.isPending ? <Loading /> : null}
            <ErrorMessage error={folder.error} />
            {head && entries.length === 0 ? (
              <EmptyState>
                {path ? NOTES.explorerEmptyFolder : "The workspace is empty."}
              </EmptyState>
            ) : null}
            {head && entries.length > 0 ? (
              <>
                <Entries
                  path={path}
                  entries={entries}
                  sort={sort}
                  selected={file}
                  onSort={chooseSort}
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
                  <FolderPager
                    shown={entries.length}
                    count={head.count}
                    loading={folder.isFetchingNextPage}
                    onMore={() => void folder.fetchNextPage()}
                  />
                ) : null}
              </>
            ) : null}
          </>
        }
        preview={
          file ? (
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
          ) : null
        }
      />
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

/**
 * The folders of one tree level of the workspace. It shares the cache of
 * the table when the table sorts by name.
 */
function useWorkspaceLevel(agentId: string, path: string): TreeLevel {
  const folder = useInfiniteQuery(
    workspaceFolderQuery(agentId, path, "name", "asc"),
  );
  const first = folder.data?.pages[0];
  if (!first) return null;
  // The tree can open only a folder that the routes can name.
  const dirs = first.entries
    .filter((e) => e.kind === "dir" && e.addressable)
    .map((e) => ({ path: e.path, entries: e.entries ?? 0 }));
  // Folders come first, so a full page that ends with a folder may have
  // more folders after it.
  const more =
    first.truncated && first.entries[first.entries.length - 1]?.kind === "dir";
  return { dirs, more };
}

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
  sort: SortState<WorkspaceSort>;
  selected: string | null;
  onSort: (column: WorkspaceSort) => void;
  onOpen: (entry: WorkspaceFolderEntry) => void;
  onDelete: (path: string) => void;
  onPin: (entry: WorkspaceFolderEntry) => void;
}) {
  const turns = path === RESULT_DIR;
  // The tool-results folder groups its turns by day when it sorts by time.
  const byDay = turns && sort.sort === "modified";
  const columns: Column<WorkspaceFolderEntry, WorkspaceSort>[] = [
    {
      id: "name",
      label: "Name",
      className: "ws-name",
      about: turns ? <Explain term="workspace.turns" /> : null,
      cell: (entry) => <NameCell entry={entry} onOpen={onOpen} />,
    },
    {
      id: "size",
      label: "Size",
      className: "ws-size",
      about: <Explain term="workspace.size" />,
      cell: (entry) =>
        entry.kind === "dir"
          ? `${formatBytes(entry.total_bytes ?? 0)} · ${(entry.entries ?? 0).toLocaleString()} ${entry.entries === 1 ? "entry" : "entries"}`
          : entry.kind === "file"
            ? formatBytes(entry.size)
            : "",
    },
    {
      id: "modified",
      label: "Modified",
      className: "ws-time",
      cell: (entry) => readableTime(entry.modified),
    },
    {
      id: "last_used",
      label: "Last used",
      className: "ws-time",
      about: <Explain term="workspace.last_used" />,
      cell: (entry) => (entry.last_used ? readableTime(entry.last_used) : ""),
    },
  ];
  return (
    <FolderTable
      columns={columns}
      entries={entries}
      sort={sort}
      onSort={onSort}
      rowKey={(entry, index) => `${index}:${entry.path}`}
      isSelected={(entry) => selected === entry.path}
      group={
        byDay
          ? {
              key: (entry) => dayKey(entry.modified),
              label: (entry) => dayLabel(entry.modified),
            }
          : undefined
      }
      actions={(entry) => (
        <span className="ws-actions">
          {canPin(entry) ? (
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
        </span>
      )}
    />
  );
}

/** Entries under keep/ are always pinned: no pin action for them. */
function canPin(entry: WorkspaceFolderEntry): boolean {
  const kept = entry.path === "keep" || entry.path.startsWith("keep/");
  return (
    entry.addressable &&
    !kept &&
    (entry.kind === "dir" || entry.kind === "file")
  );
}

function NameCell({
  entry,
  onOpen,
}: {
  entry: WorkspaceFolderEntry;
  onOpen: (entry: WorkspaceFolderEntry) => void;
}) {
  const turn = entry.kind === "dir" && isTurnFolder(entry.path);
  const canOpen =
    entry.addressable && (entry.kind === "dir" || entry.kind === "file");
  const label = turn ? turnLabel(entry.name) : entry.name;
  return (
    <>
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
    </>
  );
}
