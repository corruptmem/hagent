import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useRef, useState } from "react";
import { ApiError, HEADING, api } from "../../api/client";
import { historyQuery, itemQuery, keys } from "../../api/queries";
import type {
  ItemContent,
  ItemKind,
  ItemVersion,
  OutlineEntry,
} from "../../api/types";
import { Explain } from "../../components/Explain";
import {
  FileBody,
  ViewToggle,
  type PreviewView,
} from "../../components/explorer/FileBody";
import {
  baseName,
  previewKind,
  readableTime,
} from "../../components/explorer/paths";
import { formatBytes, formatTime } from "../../components/format";
import {
  CodeBlock,
  EmptyState,
  ErrorMessage,
  LazyDetails,
  Loading,
  TableWrap,
} from "../../components/ui";
import { NOTES } from "../../help";
import {
  MAX_SAVE_BYTES,
  MAX_WHOLE_CHARS,
  charCount,
  loadWholeFile,
  saveBodyBytes,
  wholeFileFits,
  withLf,
} from "./wholeFile";

/** What a delete needs to know about an item. */
export interface DeleteTarget {
  path: string;
  kind: ItemKind;
  version: number;
}

interface PreviewProps {
  storeId: string;
  path: string;
  /** True for a built-in store: no change actions. */
  readOnly: boolean;
  /** The name of the author of a change. */
  authorOf: (agentId: string | null) => string;
  onDelete: (target: DeleteTarget) => void;
  onClose: () => void;
}

/**
 * The preview pane of one knowledge item (task-49): the formatted text,
 * the navigation by part, page and section, the edit of a file with its
 * version, the replace of a document, the delete and the history. The
 * text is agent-written, so it renders through the shared renderers only.
 */
export function ItemPreview({
  storeId,
  path,
  readOnly,
  authorOf,
  onDelete,
  onClose,
}: PreviewProps) {
  const [section, setSection] = useState("");
  // While a section loads, the text of the last read stays, so the
  // controls do not jump. The whole item never shows placeholder text:
  // the editor must open only on the whole text from the server.
  const item = useQuery({
    ...itemQuery(storeId, path, section),
    placeholderData: (previous) => (section ? previous : undefined),
  });
  const current = item.data?.version;
  const missing = item.error instanceof ApiError && item.error.status === 404;
  // A 404 of a section is a missing page or heading, not a missing item.
  const gone = missing && section === "";

  return (
    <section className="ws-preview item-preview" aria-label={`Item ${path}`}>
      <div className="ws-preview-head">
        <h3 className="ws-preview-title">
          <code>{baseName(path)}</code>
        </h3>
        <div className="actions">
          <button type="button" onClick={onClose}>
            Close
          </button>
          <Explain term="store.preview" />
        </div>
      </div>
      <p className="help ws-preview-meta">
        <code>{path}</code>
      </p>
      {gone ? (
        <p className="muted">{NOTES.storeMissing}</p>
      ) : (
        <ErrorMessage error={item.error} />
      )}
      {missing && section ? (
        <button
          type="button"
          onClick={() => {
            setSection("");
          }}
        >
          Whole item
        </button>
      ) : null}
      {item.data ? (
        <ItemBody
          // A new version does not mount the body again, so an open editor
          // keeps its draft and a save meets the version conflict.
          key={section}
          storeId={storeId}
          item={item.data}
          stale={item.isPlaceholderData}
          section={section}
          readOnly={readOnly}
          authorOf={authorOf}
          onSection={setSection}
          onReload={() => {
            setSection("");
            void item.refetch();
          }}
          onDelete={onDelete}
        />
      ) : item.isPending ? (
        <Loading />
      ) : null}
      {gone ? (
        <History storeId={storeId} path={path} currentVersion={undefined} />
      ) : item.data ? (
        <LazyDetails summary="History" className="item-history">
          {() => (
            <History storeId={storeId} path={path} currentVersion={current} />
          )}
        </LazyDetails>
      ) : null}
    </section>
  );
}

/** The file type for the preview: files from the name, else Markdown. */
function contentType(item: ItemContent): string {
  if (item.kind === "document") return item.media_type ?? "text/plain";
  const name = item.path.toLowerCase();
  if (name.endsWith(".json")) return "application/json";
  if (name.endsWith(".csv")) return "text/csv";
  if (name.endsWith(".txt") || name.endsWith(".log")) return "text/plain";
  return "text/markdown";
}

/** The `section` value and the label of one outline entry. */
function outlineOption(entry: OutlineEntry): [string, string] | null {
  if (entry.heading) {
    const label =
      entry.page !== undefined
        ? `Page ${entry.page}: ${entry.heading}`
        : entry.heading;
    return [`${HEADING}${entry.heading}`, label];
  }
  if (entry.page !== undefined)
    return [`page ${entry.page}`, `Page ${entry.page}`];
  return null;
}

function ItemBody({
  storeId,
  item,
  stale,
  section,
  readOnly,
  authorOf,
  onSection,
  onReload,
  onDelete,
}: {
  storeId: string;
  item: ItemContent;
  /** True while the text is the placeholder of an earlier read. */
  stale: boolean;
  section: string;
  readOnly: boolean;
  authorOf: (agentId: string | null) => string;
  onSection: (section: string) => void;
  onReload: () => void;
  onDelete: (target: DeleteTarget) => void;
}) {
  const client = useQueryClient();
  const parts = item.parts ?? 1;
  const part = item.part ?? 1;
  // A save sends the whole file. So the editor opens only on the whole
  // text of a file in one part, as the server sent it: never on a part, a
  // page, a section or the placeholder text of an earlier read.
  const wholeText =
    item.section === undefined &&
    item.page === undefined &&
    item.part === undefined &&
    parts <= 1;
  const editable =
    !readOnly && item.kind === "file" && wholeText && section === "" && !stale;
  // A file in parts opens only through a load of all its parts (task-54):
  // the join checks the version of each part and the size of the file.
  const multiPart =
    !readOnly && item.kind === "file" && parts > 1 && item.part !== undefined;
  const fits = wholeFileFits(parts);
  // The edit keeps the text and the version that it started from. A new
  // version during the edit therefore makes the save fail with a
  // version conflict instead of a silent overwrite or a lost draft.
  const [edit, setEdit] = useState<{
    base: number;
    text: string;
    parts: number;
  } | null>(null);
  const editing = edit !== null;
  const [draft, setDraft] = useState("");
  const [view, setView] = useState<PreviewView>("formatted");
  const loadWhole = useMutation({
    mutationFn: () => loadWholeFile(storeId, item.path, parts),
    onSuccess: async (whole) => {
      save.reset();
      setDraft(whole.text);
      setEdit({ base: whole.version, text: whole.text, parts });
      // The preview can show an older part: read it again, so the note
      // about a newer version compares with the current version.
      await client.invalidateQueries({
        queryKey: [...keys.store(storeId), "item", item.path],
      });
    },
  });
  const draftChars = editing ? charCount(draft) : 0;
  const draftBytes = useMemo(
    () => (edit ? saveBodyBytes(draft, edit.base) : 0),
    [draft, edit],
  );
  const draftTooManyChars = draftChars > MAX_WHOLE_CHARS;
  const draftTooManyBytes = draftBytes > MAX_SAVE_BYTES;
  const draftTooLarge = draftTooManyChars || draftTooManyBytes;
  // A textarea gives LF line ends: a change of the line ends alone is no
  // change of the text.
  const unchanged = edit !== null && withLf(draft) === withLf(edit.text);
  const save = useMutation({
    mutationFn: () => {
      if (!edit) throw new Error("No edit is open.");
      return api.putFile(storeId, item.path, draft, edit.base);
    },
    onSuccess: async () => {
      setEdit(null);
      await client.invalidateQueries({ queryKey: keys.store(storeId) });
    },
  });
  const conflict =
    save.error instanceof ApiError && save.error.code === "version_conflict";

  const options = new Map<string, string>();
  for (const entry of item.outline ?? []) {
    const option = outlineOption(entry);
    if (option && !options.has(option[0])) options.set(option[0], option[1]);
  }
  const partial = parts > 1 || section !== "";
  const shown =
    item.section !== undefined
      ? item.section
      : item.page !== undefined
        ? `page ${item.page}`
        : null;
  const kind = previewKind(item.path, contentType(item));
  const pages = item.kind === "document" ? (item.pages ?? 0) : 0;

  return (
    <div className="item-body">
      <p className="help">
        {item.kind} · version {item.version} · {formatBytes(item.size)} ·
        changed{" "}
        <time title={formatTime(item.updated_at)}>
          {readableTime(item.updated_at)}
        </time>{" "}
        by {authorOf(item.updated_by_agent_id)}
        {item.media_type ? ` · ${item.media_type}` : ""}
        {pages ? ` · ${pages} pages` : ""}
      </p>
      <div className="item-actions">
        {editable && !editing ? (
          <button
            type="button"
            onClick={() => {
              save.reset();
              setDraft(item.content);
              setEdit({ base: item.version, text: item.content, parts: 1 });
            }}
          >
            Edit
          </button>
        ) : null}
        {multiPart && fits && !editing ? (
          <button
            type="button"
            disabled={stale || loadWhole.isPending}
            aria-busy={loadWhole.isPending}
            onClick={() => {
              loadWhole.mutate();
            }}
          >
            Load whole file to edit
          </button>
        ) : null}
        {item.kind === "document" && !readOnly ? (
          <ReplaceDocument storeId={storeId} path={item.path} />
        ) : null}
        {readOnly ? null : (
          <button
            type="button"
            className="danger"
            onClick={() => {
              onDelete({
                path: item.path,
                kind: item.kind,
                version: item.version,
              });
            }}
          >
            Delete
          </button>
        )}
      </div>
      {loadWhole.error && !editing ? (
        <div className="item-actions">
          <ErrorMessage error={loadWhole.error} />
          <button
            type="button"
            onClick={() => {
              loadWhole.reset();
              onReload();
            }}
          >
            Load the current version
          </button>
        </div>
      ) : null}
      {editing ? (
        <div className="item-editor">
          {edit.parts > 1 ? (
            <p className="help">{NOTES.storeWholeLoaded(String(edit.parts))}</p>
          ) : null}
          <textarea
            aria-label="File content"
            className="content"
            rows={18}
            value={draft}
            onChange={(e) => {
              setDraft(e.target.value);
            }}
          />
          {edit.text.includes("\r") ? (
            <p className="help">{NOTES.storeLineEnds}</p>
          ) : null}
          {draftTooManyChars ? (
            <p className="warning" role="note">
              {NOTES.storeDraftTooLarge(draftChars.toLocaleString("en"))}
            </p>
          ) : draftTooManyBytes ? (
            <p className="warning" role="note">
              {NOTES.storeDraftTooManyBytes(draftBytes.toLocaleString("en"))}
            </p>
          ) : null}
          {item.version > edit.base && !conflict ? (
            <p className="warning" role="note">
              {NOTES.storeChangedWhileEditing(String(item.version))}
            </p>
          ) : null}
          {conflict ? (
            <div className="error-box" role="alert">
              Another change saved a newer version. Your change is not saved.{" "}
              <button
                type="button"
                onClick={() => {
                  setEdit(null);
                  save.reset();
                  onReload();
                }}
              >
                Load the current version
              </button>
            </div>
          ) : (
            <ErrorMessage error={save.error} />
          )}
          <div className="item-actions">
            <button
              type="button"
              className="primary"
              disabled={unchanged || draftTooLarge || save.isPending}
              aria-busy={save.isPending}
              onClick={() => {
                save.mutate();
              }}
            >
              Save file
            </button>
            <button
              type="button"
              onClick={() => {
                setEdit(null);
              }}
            >
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <>
          <Navigation
            parts={parts}
            part={part}
            pages={pages}
            page={item.page}
            section={section}
            options={options}
            onSection={onSection}
          />
          {parts > 1 ? (
            <p className="warning">
              {NOTES.storePart(`${part} of ${parts}`)}
              {multiPart
                ? ` ${fits ? NOTES.storeLargeFile : NOTES.storeWholeTooLarge(String(parts))}`
                : ""}
            </p>
          ) : null}
          {shown ? <p className="help">{NOTES.storeSection(shown)}</p> : null}
          {kind !== "text" ? (
            <ViewToggle name="item-view" view={view} onChange={setView} />
          ) : null}
          <div className="item-text" aria-label="Item text" role="region">
            <FileBody
              kind={view === "plain" ? "text" : kind}
              text={item.content}
              size={partial ? item.content.length : item.size}
              complete={parts === 1}
            />
          </div>
        </>
      )}
    </div>
  );
}

/** The part, page and section controls of a large or long item. */
function Navigation({
  parts,
  part,
  pages,
  page,
  section,
  options,
  onSection,
}: {
  parts: number;
  part: number;
  pages: number;
  page: number | undefined;
  section: string;
  options: ReadonlyMap<string, string>;
  onSection: (section: string) => void;
}) {
  const sectionValue = options.has(section) ? section : "";
  if (parts <= 1 && pages <= 0 && options.size === 0) return null;
  return (
    <div className="item-nav">
      {options.size > 0 ? (
        <label className="inline">
          Section{" "}
          <select
            aria-label="Section"
            value={sectionValue}
            onChange={(e) => {
              onSection(e.target.value);
            }}
          >
            <option value="">Whole item</option>
            {[...options].map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </label>
      ) : null}
      {parts > 1 ? (
        <span className="item-parts">
          <button
            type="button"
            disabled={part <= 1}
            onClick={() => {
              onSection(`part ${part - 1}`);
            }}
          >
            Previous part
          </button>
          <select
            aria-label="Part"
            value={`part ${part}`}
            onChange={(e) => {
              onSection(e.target.value);
            }}
          >
            {Array.from({ length: parts }, (_, i) => (
              <option key={i} value={`part ${i + 1}`}>
                Part {i + 1} of {parts}
              </option>
            ))}
          </select>
          <button
            type="button"
            disabled={part >= parts}
            onClick={() => {
              onSection(`part ${part + 1}`);
            }}
          >
            Next part
          </button>
        </span>
      ) : null}
      {pages > 0 ? (
        <span className="item-pages">
          <button
            type="button"
            disabled={page === undefined || page <= 1}
            onClick={() => {
              onSection(`page ${(page ?? 2) - 1}`);
            }}
          >
            Previous page
          </button>
          <span>
            {page === undefined ? "All pages" : `Page ${page} of ${pages}`}
          </span>
          <button
            type="button"
            disabled={page !== undefined && page >= pages}
            onClick={() => {
              onSection(`page ${(page ?? 0) + 1}`);
            }}
          >
            {page === undefined ? "First page" : "Next page"}
          </button>
        </span>
      ) : null}
    </div>
  );
}

function ReplaceDocument({ storeId, path }: { storeId: string; path: string }) {
  const client = useQueryClient();
  const input = useRef<HTMLInputElement>(null);
  const replace = useMutation({
    mutationFn: (file: File) => api.replaceDocument(storeId, path, file),
    onSuccess: () =>
      client.invalidateQueries({ queryKey: keys.store(storeId) }),
    onSettled: () => {
      if (input.current) input.current.value = "";
    },
  });
  return (
    <span className="upload">
      <label className="button">
        Replace document
        <input
          ref={input}
          type="file"
          aria-label="Replace document"
          className="visually-hidden"
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) replace.mutate(file);
          }}
        />
      </label>
      {replace.isPending ? <Loading inline text="Uploading…" /> : null}
      <ErrorMessage error={replace.error} />
    </span>
  );
}

function History({
  storeId,
  path,
  currentVersion,
}: {
  storeId: string;
  path: string;
  currentVersion: number | undefined;
}) {
  const client = useQueryClient();
  const history = useQuery(historyQuery(storeId, path));
  const [viewing, setViewing] = useState<ItemVersion | null>(null);
  const view = useMutation({
    mutationFn: (version: number) => api.historyVersion(storeId, path, version),
    onSuccess: setViewing,
  });
  const restore = useMutation({
    mutationFn: (version: number) =>
      api.restoreItem(storeId, path, version, currentVersion),
    onSuccess: async () => {
      setViewing(null);
      await client.invalidateQueries({ queryKey: keys.store(storeId) });
    },
  });

  if (history.error) {
    return history.error instanceof ApiError && history.error.status === 404 ? (
      <EmptyState>No history for this path.</EmptyState>
    ) : (
      <ErrorMessage error={history.error} />
    );
  }
  if (!history.data) return <Loading />;
  return (
    <div className="item-history-body">
      <h4>History</h4>
      <p className="help">{NOTES.storeHistory}</p>
      <ErrorMessage error={view.error ?? restore.error} />
      <TableWrap>
        <table className="data" aria-label="History">
          <thead>
            <tr>
              <th>Version</th>
              <th>Change</th>
              <th>Author</th>
              <th>Size</th>
              <th>Time</th>
              <th>
                <span className="visually-hidden">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {history.data.map((v) => {
              const restorable =
                v.kind === "file" && !v.deleted && v.version !== currentVersion;
              return (
                <tr key={v.version}>
                  <td>{v.version}</td>
                  <td>{v.change}</td>
                  <td>{v.author}</td>
                  <td>{formatBytes(v.size)}</td>
                  <td>{formatTime(v.created_at)}</td>
                  <td className="actions">
                    {v.kind === "file" && !v.deleted ? (
                      <button
                        type="button"
                        onClick={() => {
                          view.mutate(v.version);
                        }}
                      >
                        View {v.version}
                      </button>
                    ) : null}
                    {restorable ? (
                      <button
                        type="button"
                        onClick={() => {
                          restore.mutate(v.version);
                        }}
                      >
                        Restore {v.version}
                      </button>
                    ) : null}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </TableWrap>
      {viewing ? (
        <div className="panel" aria-label={`Version ${viewing.version}`}>
          <p className="muted">Version {viewing.version}</p>
          <CodeBlock variant="content">{viewing.content ?? ""}</CodeBlock>
          <button
            type="button"
            onClick={() => {
              setViewing(null);
            }}
          >
            Close version
          </button>
        </div>
      ) : null}
    </div>
  );
}
