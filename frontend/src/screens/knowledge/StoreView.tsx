import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useCallback, useRef, useState } from "react";
import { ApiError, api } from "../../api/client";
import {
  agentsQuery,
  keys,
  storeFolderQuery,
  storeQuery,
  storesQuery,
} from "../../api/queries";
import type {
  ConfirmedEstimate,
  Store,
  StoreFolderEntry,
  StoreFolderSort,
} from "../../api/types";
import { EstimateDialog } from "../../components/EmbeddingEstimate";
import { confirmedOf, estimateOf } from "../../components/estimate";
import { useStoreHarnesses } from "../../harnesses/descriptors";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Explain } from "../../components/Explain";
import {
  Breadcrumbs,
  ExplorerLayout,
  FolderPager,
  FolderTable,
  type Column,
  type ExplorerPlace,
} from "../../components/explorer/Explorer";
import {
  FolderTree,
  type TreeLevel,
} from "../../components/explorer/FolderTree";
import {
  useFolderSort,
  caseless,
  useTreeState,
  type SortState,
} from "../../components/explorer/hooks";
import { parentOf, readableTime } from "../../components/explorer/paths";
import { formatBytes } from "../../components/format";
import { HelpText, Intro } from "../../components/helpText";
import { helpId } from "../../components/helpProps";
import {
  Dialog,
  EmptyState,
  Loading,
  PageHeader,
  StatusChip,
} from "../../components/ui";
import { BUILTIN, NOTES, STORE_FIELDS } from "../../help";
import { ItemPreview, type DeleteTarget } from "./ItemPreview";
import { AttachedAgents, StoreType } from "./KnowledgeList";

const NAME_SORT: SortState<StoreFolderSort> = { sort: "name", order: "asc" };

/**
 * One store: its settings, its agents, and its items as a file explorer
 * (task-49). The route keeps the open folder and the selected item in the
 * URL search (`path`, `file`).
 */
export function StoreView({
  storeId,
  path,
  file,
  onOpen,
}: {
  storeId: string;
  path: string;
  file: string | null;
  onOpen: (place: ExplorerPlace) => void;
}) {
  const store = useQuery(storeQuery(storeId));
  if (store.error) return <ErrorMessage error={store.error} />;
  if (!store.data) return <Loading />;
  const data = store.data;

  return (
    <section>
      <nav className="breadcrumb" aria-label="Location">
        <Link to="/knowledge">Knowledge</Link>
        <span aria-hidden="true">›</span>
        <span aria-current="page">{data.name}</span>
      </nav>
      <PageHeader
        title={
          <>
            {data.name}{" "}
            {data.private ? <StatusChip tone="info">private</StatusChip> : null}
          </>
        }
        count={<StoreType store={data} />}
      />
      <Intro id="store" />
      {data.builtin ? (
        <p className="warning-box" role="note">
          {BUILTIN.store}
        </p>
      ) : null}
      {data.copy_of ? <CopyNote original={data.copy_of} /> : null}
      <h2>Items</h2>
      <StoreItems store={data} path={path} file={file} onOpen={onOpen} />
      {/* The settings come after the items: a person opens a store to
          read its items (task-56). */}
      <details className="section-details">
        <summary>Store settings and attached agents</summary>
        <StoreSettings key={data.updated_at} store={data} />
        <h2>Attached to</h2>
        <AttachedAgents store={data} />
      </details>
    </section>
  );
}

/** The update to one store for each agent type copied this store. */
function CopyNote({ original }: { original: string }) {
  const stores = useQuery(storesQuery());
  const source = stores.data?.find((s) => s.id === original);
  return (
    <p className="warning-box" role="note">
      An update copied this store from{" "}
      {source ? (
        <>
          <Link to="/knowledge/$storeId" params={{ storeId: source.id }}>
            {source.name}
          </Link>{" "}
          (<StoreType store={source} />)
        </>
      ) : (
        "a store that is deleted"
      )}
      . A change of one store does not change the other.
    </p>
  );
}

function StoreSettings({ store }: { store: Store }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const [name, setName] = useState(store.name);
  const [description, setDescription] = useState(store.description);
  const [limit, setLimit] = useState(String(store.size_limit));
  const harnesses = useStoreHarnesses();
  const [kind, setKind] = useState(store.agent_kind);
  const fixedKind =
    store.private || store.builtin === true || store.attached.length > 0;
  const [confirm, setConfirm] = useState(false);
  const changes = {
    ...(name !== store.name ? { name: name.trim() } : {}),
    ...(description !== store.description ? { description } : {}),
    ...(limit !== String(store.size_limit)
      ? { size_limit: Number(limit) }
      : {}),
  };
  const fieldsDirty = Object.keys(changes).length > 0;
  const dirty = fieldsDirty || kind !== store.agent_kind;

  const save = useMutation({
    // One request, so that a refusal saves nothing.
    mutationFn: (confirmed: ConfirmedEstimate | null) =>
      api.updateStore(store.id, {
        ...changes,
        ...(kind !== null && kind !== store.agent_kind
          ? {
              agent_kind: kind,
              ...(confirmed ? { confirm_estimate: confirmed } : {}),
            }
          : {}),
      }),
    onSuccess: async (updated) => {
      client.setQueryData(keys.store(store.id), updated);
      await client.invalidateQueries({ queryKey: keys.stores });
    },
  });
  const estimate = estimateOf(save.error);
  const remove = useMutation({
    mutationFn: () => api.deleteStore(store.id),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: keys.stores });
      await navigate({ to: "/knowledge" });
    },
  });
  const inUse =
    remove.error instanceof ApiError && remove.error.code === "store_in_use";

  return (
    <form
      className="panel"
      aria-label="Store settings"
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate(null);
      }}
    >
      <div className="row">
        <div className="field">
          <label htmlFor="edit-store-name">{STORE_FIELDS.name.label}</label>
          <input
            id="edit-store-name"
            data-path="store.name"
            aria-describedby={helpId("edit-store.name")}
            value={name}
            onChange={(e) => {
              setName(e.target.value);
            }}
          />
          <HelpText path="edit-store.name" text={STORE_FIELDS.name} />
        </div>
        <div className="field">
          <label htmlFor="edit-store-limit">
            {STORE_FIELDS.size_limit.label}
          </label>
          <input
            id="edit-store-limit"
            data-path="store.size_limit"
            aria-describedby={`${helpId("edit-store.size_limit")} edit-store-usage`}
            type="number"
            min={1000}
            value={limit}
            onChange={(e) => {
              setLimit(e.target.value);
            }}
          />
          <HelpText
            path="edit-store.size_limit"
            text={STORE_FIELDS.size_limit}
          />
          <span className="help" id="edit-store-usage">
            In use: {formatBytes(store.size)}. {store.files} files,{" "}
            {store.documents} documents.
          </span>
        </div>
      </div>
      <div className="field">
        <label htmlFor="edit-store-kind">{STORE_FIELDS.agent_kind.label}</label>
        <select
          id="edit-store-kind"
          data-path="store.agent_kind"
          aria-describedby={helpId("edit-store.agent_kind")}
          disabled={fixedKind}
          value={kind ?? ""}
          onChange={(e) => {
            setKind(e.target.value);
          }}
        >
          {harnesses.map((h) => (
            <option key={h.kind} value={h.kind}>
              {h.title}
            </option>
          ))}
        </select>
        <HelpText path="edit-store.agent_kind" text={STORE_FIELDS.agent_kind} />
      </div>
      <div className="field">
        <label htmlFor="edit-store-description">
          {STORE_FIELDS.description.label}
        </label>
        <textarea
          id="edit-store-description"
          data-path="store.description"
          aria-describedby={helpId("edit-store.description")}
          rows={2}
          value={description}
          onChange={(e) => {
            setDescription(e.target.value);
          }}
        />
        <HelpText
          path="edit-store.description"
          text={STORE_FIELDS.description}
        />
      </div>
      <ErrorMessage error={estimate ? null : save.error} />
      {estimate ? (
        <EstimateDialog
          estimate={estimate}
          confirmed={save.variables ?? null}
          onClose={() => {
            save.reset();
          }}
          onConfirm={() => {
            save.mutate(confirmedOf(estimate));
          }}
        />
      ) : null}
      <button
        type="submit"
        className="primary"
        disabled={!dirty || save.isPending}
        aria-busy={save.isPending}
      >
        Save store
      </button>{" "}
      <button
        type="button"
        className="danger"
        onClick={() => {
          remove.reset();
          setConfirm(true);
        }}
      >
        Delete store
      </button>
      {confirm ? (
        <Dialog
          label="Delete store"
          onClose={() => {
            setConfirm(false);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setConfirm(false);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className="danger"
                onClick={() => {
                  remove.mutate();
                }}
              >
                Delete
              </button>
            </>
          }
        >
          <p>
            Delete <strong>{store.name}</strong> with all its files, documents
            and their history? This cannot be undone.
          </p>
          {inUse ? (
            <p className="error">
              Agents attach this store. Detach it from each agent first, or
              delete the agent with its private store.
            </p>
          ) : (
            <ErrorMessage error={remove.error} />
          )}
        </Dialog>
      ) : null}
    </form>
  );
}

/** The folders of one tree level of a store. It shares the cache of the
 * table when the table sorts by name. */
function useStoreLevel(storeId: string, path: string): TreeLevel {
  const folder = useInfiniteQuery(
    storeFolderQuery(storeId, path, "name", "asc"),
  );
  const first = folder.data?.pages[0];
  if (!first) return null;
  const dirs = first.entries
    .filter((e) => e.kind === "dir")
    .map((e) => ({ path: e.path, entries: e.entries ?? 0 }));
  return { dirs, more: dirs.length < first.folders };
}

function StoreItems({
  store,
  path,
  file,
  onOpen,
}: {
  store: Store;
  path: string;
  file: string | null;
  onOpen: (place: ExplorerPlace) => void;
}) {
  const storeId = store.id;
  const readOnly = store.builtin === true;
  const client = useQueryClient();
  const agents = useQuery(agentsQuery());
  const authorOf = (agentId: string | null): string => {
    if (!agentId) return "a user";
    const agent = agents.data?.find((a) => a.id === agentId);
    return agent ? agent.name : "an agent";
  };
  const [sort, chooseSort] = useFolderSort<StoreFolderSort>(
    path,
    () => NAME_SORT,
    (column) => column === "name" || column === "kind",
  );
  const folder = useInfiniteQuery(
    storeFolderQuery(storeId, path, sort.sort, sort.order),
  );
  // Store paths do not depend on case, as in the folder listing.
  const tree = useTreeState(path, caseless);
  const useLevel = useCallback(
    // eslint-disable-next-line react-hooks/rules-of-hooks -- the tree calls it as a hook
    (p: string) => useStoreLevel(storeId, p),
    [storeId],
  );
  const [newFile, setNewFile] = useState(false);
  const [pending, setPending] = useState<DeleteTarget | null>(null);
  const remove = useMutation({
    mutationFn: (target: DeleteTarget) =>
      api.deleteItem(storeId, target.path, target.version),
    onSuccess: async (_data, target) => {
      setPending(null);
      const last = (folder.data?.pages[0]?.items ?? 0) <= 1;
      if (last && path) onOpen({ path: parentOf(path), file: null });
      else if (file === target.path) onOpen({ path, file: null });
      await client.invalidateQueries({ queryKey: keys.store(storeId) });
    },
  });
  const conflict =
    remove.error instanceof ApiError &&
    remove.error.code === "version_conflict";
  const ask = (target: DeleteTarget) => {
    remove.reset();
    setPending(target);
  };
  const open = (next: string) => {
    onOpen({ path: next, file: null });
  };
  const pages = folder.data?.pages;
  const head = pages?.[0];
  const entries = pages?.flatMap((p) => p.entries) ?? [];

  return (
    <section className="ws store-items" aria-label="Items">
      {readOnly ? null : (
        <div className="toolbar">
          <UploadDocument
            storeId={storeId}
            folder={path}
            onUploaded={(uploaded) => {
              onOpen({ path: parentOf(uploaded), file: uploaded });
            }}
          />
          <button
            type="button"
            onClick={() => {
              setNewFile(true);
            }}
          >
            New file
          </button>
          <OpenPath
            onOpen={(p) => {
              onOpen({ path: parentOf(p), file: p });
            }}
          />
        </div>
      )}
      {readOnly ? (
        <OpenPath
          onOpen={(p) => {
            onOpen({ path: parentOf(p), file: p });
          }}
        />
      ) : null}
      {newFile ? (
        <NewFile
          storeId={storeId}
          folder={path}
          onDone={(created) => {
            setNewFile(false);
            if (created) onOpen({ path: parentOf(created), file: created });
          }}
        />
      ) : null}
      <Breadcrumbs path={path} rootLabel={store.name} onOpen={open} />
      <ExplorerLayout
        tree={
          <FolderTree
            keyOf={caseless}
            rootLabel={store.name}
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
                {path ? NOTES.explorerEmptyFolder : NOTES.storeEmpty}
              </EmptyState>
            ) : null}
            {head && entries.length > 0 ? (
              <>
                <Entries
                  entries={entries}
                  sort={sort}
                  selected={file}
                  readOnly={readOnly}
                  authorOf={authorOf}
                  onSort={chooseSort}
                  onOpen={(entry) => {
                    if (entry.kind === "dir") open(entry.path);
                    else onOpen({ path, file: entry.path });
                  }}
                  onDelete={ask}
                />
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
            <ItemPreview
              key={file}
              storeId={storeId}
              path={file}
              readOnly={readOnly}
              authorOf={authorOf}
              onDelete={ask}
              onClose={() => {
                onOpen({ path, file: null });
              }}
            />
          ) : null
        }
      />
      {pending ? (
        <Dialog
          label="Delete item"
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
                Delete item
              </button>
            </>
          }
        >
          <p>
            Delete <strong>{pending.path}</strong>?{" "}
            {pending.kind === "file"
              ? "The history keeps its versions, so you can restore it."
              : "A document cannot be restored. Upload it again if you need it."}
          </p>
          {conflict ? (
            <p className="error" role="alert">
              Another change saved a newer version, so the item is not deleted.
              Close this dialog and check the item first.
            </p>
          ) : (
            <ErrorMessage error={remove.error} />
          )}
        </Dialog>
      ) : null}
    </section>
  );
}

function Entries({
  entries,
  sort,
  selected,
  readOnly,
  authorOf,
  onSort,
  onOpen,
  onDelete,
}: {
  entries: StoreFolderEntry[];
  sort: SortState<StoreFolderSort>;
  selected: string | null;
  readOnly: boolean;
  authorOf: (agentId: string | null) => string;
  onSort: (column: StoreFolderSort) => void;
  onOpen: (entry: StoreFolderEntry) => void;
  onDelete: (target: DeleteTarget) => void;
}) {
  const columns: Column<StoreFolderEntry, StoreFolderSort>[] = [
    {
      id: "name",
      label: "Name",
      className: "ws-name",
      cell: (entry) => (
        <button
          type="button"
          className={`link ws-${entry.kind === "dir" ? "dir" : "file"}`}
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
          {entry.name}
          {entry.kind === "dir" ? "/" : ""}
        </button>
      ),
    },
    {
      id: "kind",
      label: "Kind",
      about: <Explain term="store.kind" />,
      cell: (entry) =>
        entry.kind === "dir"
          ? "folder"
          : entry.pages
            ? `${entry.kind} (${entry.pages} pages)`
            : entry.kind,
    },
    {
      id: "size",
      label: "Size",
      className: "ws-size",
      about: <Explain term="store.size" />,
      cell: (entry) =>
        entry.kind === "dir"
          ? `${formatBytes(entry.total_bytes ?? 0)} · ${(entry.entries ?? 0).toLocaleString()} ${entry.entries === 1 ? "item" : "items"}`
          : formatBytes(entry.size),
    },
    {
      id: "version",
      label: "Version",
      about: <Explain term="store.version" />,
      cell: (entry) => entry.version ?? "",
    },
    {
      id: "updated",
      label: "Changed",
      className: "ws-time",
      cell: (entry) => readableTime(entry.updated_at),
    },
    {
      id: "updated_by",
      label: "By",
      about: <Explain term="store.updated_by" />,
      cell: (entry) =>
        entry.kind === "dir" ? "" : authorOf(entry.updated_by_agent_id),
    },
  ];
  return (
    <FolderTable
      columns={columns}
      entries={entries}
      sort={sort}
      onSort={onSort}
      rowKey={(entry, index) => `${index}:${entry.kind}:${entry.path}`}
      isSelected={(entry) =>
        entry.kind !== "dir" &&
        selected !== null &&
        caseless(selected) === caseless(entry.path)
      }
      actions={
        readOnly
          ? undefined
          : (entry) =>
              entry.kind === "dir" || entry.version === null ? null : (
                <button
                  type="button"
                  className="danger"
                  aria-label={`Delete ${entry.path}`}
                  onClick={() => {
                    onDelete({
                      path: entry.path,
                      kind: entry.kind === "document" ? "document" : "file",
                      version: entry.version ?? 0,
                    });
                  }}
                >
                  Delete
                </button>
              )
      }
    />
  );
}

const ACCEPT = ".pdf,.md,.markdown,.txt,.text,.html,.htm";

function UploadDocument({
  storeId,
  folder,
  onUploaded,
}: {
  storeId: string;
  folder: string;
  onUploaded: (path: string) => void;
}) {
  const client = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const upload = useMutation({
    mutationFn: (file: File) => api.uploadDocument(storeId, file, folder),
    onSuccess: async (result) => {
      await client.invalidateQueries({ queryKey: keys.store(storeId) });
      onUploaded(result.path);
    },
    onSettled: () => {
      if (input.current) input.current.value = "";
    },
  });
  const exists =
    upload.error instanceof ApiError && upload.error.code === "document_exists";
  return (
    <span className="upload">
      <label className="button">
        Upload document
        <input
          ref={input}
          type="file"
          accept={ACCEPT}
          aria-label="Upload document"
          aria-describedby="store-upload-help"
          className="visually-hidden"
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) upload.mutate(file);
          }}
        />
      </label>
      <small className="help" id="store-upload-help">
        {NOTES.storeUpload}
      </small>
      {upload.isPending ? <Loading inline text="Uploading…" /> : null}
      {exists ? (
        <span className="error">
          A document with this name exists. Open it and use Replace.
        </span>
      ) : (
        <ErrorMessage error={upload.error} />
      )}
    </span>
  );
}

function NewFile({
  storeId,
  folder,
  onDone,
}: {
  storeId: string;
  folder: string;
  onDone: (path: string | null) => void;
}) {
  const client = useQueryClient();
  const [path, setPath] = useState(folder ? `${folder}/` : "");
  const [content, setContent] = useState("");
  const create = useMutation({
    mutationFn: () => api.putFile(storeId, path.trim(), content),
    onSuccess: async (result) => {
      await client.invalidateQueries({ queryKey: keys.store(storeId) });
      onDone(result.path);
    },
  });
  return (
    <form
      className="panel"
      aria-label="New file"
      onSubmit={(e) => {
        e.preventDefault();
        create.mutate();
      }}
    >
      <div className="field">
        <label htmlFor="new-file-path">Path</label>
        <input
          id="new-file-path"
          placeholder="notes/rooms.md"
          aria-describedby={folder ? "new-file-path-help" : undefined}
          value={path}
          onChange={(e) => {
            setPath(e.target.value);
          }}
        />
        {folder ? (
          <span className="help" id="new-file-path-help">
            {NOTES.storeNewFileFolder(folder)}
          </span>
        ) : null}
      </div>
      <div className="field">
        <label htmlFor="new-file-content">Content (Markdown)</label>
        <textarea
          id="new-file-content"
          rows={10}
          value={content}
          onChange={(e) => {
            setContent(e.target.value);
          }}
        />
      </div>
      <ErrorMessage error={create.error} />
      <button
        type="submit"
        className="primary"
        disabled={!path.trim() || create.isPending}
        aria-busy={create.isPending}
      >
        Create file
      </button>{" "}
      <button
        type="button"
        onClick={() => {
          onDone(null);
        }}
      >
        Cancel
      </button>
    </form>
  );
}

/**
 * Open an item by its path. The explorer does not show deleted files, so
 * this is the way to restore one.
 */
function OpenPath({ onOpen }: { onOpen: (path: string) => void }) {
  const [path, setPath] = useState("");
  return (
    <form
      className="inline"
      aria-label="Open a path"
      onSubmit={(e) => {
        e.preventDefault();
        if (path.trim()) onOpen(path.trim());
      }}
    >
      <input
        aria-label="Path to open"
        aria-describedby="store-open-help"
        placeholder="Path, also of a deleted file"
        value={path}
        onChange={(e) => {
          setPath(e.target.value);
        }}
      />
      <button type="submit" disabled={!path.trim()}>
        Open
      </button>
      <small className="help" id="store-open-help">
        {NOTES.storeOpenPath}
      </small>
    </form>
  );
}
