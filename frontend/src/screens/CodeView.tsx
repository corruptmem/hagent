import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useCallback } from "react";
import {
  codeChangesQuery,
  codeCommitQuery,
  codeCommitsQuery,
  codeFileQuery,
  codeFolderQuery,
  codeStorageQuery,
  type CodeEntry,
  type CodeFileChange,
} from "../api/code";
import {
  Breadcrumbs,
  ExplorerLayout,
  FolderPager,
} from "../components/explorer/Explorer";
import { FolderTree, type TreeLevel } from "../components/explorer/FolderTree";
import { useTreeState } from "../components/explorer/hooks";
import { baseName, readableTime } from "../components/explorer/paths";
import { formatBytes } from "../components/format";
import { Intro } from "../components/helpText";
import { EmptyState, ErrorMessage, Loading, TableWrap } from "../components/ui";
import { NOTES } from "../help";

/** The three parts of the Code view. */
export type CodeSection = "files" | "commits" | "changes";

const CODE_SECTIONS: [CodeSection, string][] = [
  ["files", "Files"],
  ["commits", "Commits"],
  ["changes", "Uncommitted changes"],
];

/** The place of the Code view. The route keeps it in the URL search. */
export interface CodePlace {
  view: CodeSection;
  path: string;
  file: string | null;
  commit: string | null;
}

/**
 * The repository of a code agent, read-only (TASK-66.13.1): the files of
 * the working tree, the commits of `main` with their diffs, and the
 * uncommitted changes. The view never writes to the repository.
 */
export function CodeView({
  agentId,
  place,
  onOpen,
}: {
  agentId: string;
  place: CodePlace;
  onOpen: (place: CodePlace) => void;
}) {
  return (
    <section className="ws code-view">
      <Intro id="code" />
      <nav className="code-sections" aria-label="Code view">
        {CODE_SECTIONS.map(([view, label]) => (
          <button
            key={view}
            type="button"
            className={place.view === view ? "active" : undefined}
            aria-current={place.view === view ? "page" : undefined}
            onClick={() => {
              onOpen({ view, path: "", file: null, commit: null });
            }}
          >
            {label}
          </button>
        ))}
      </nav>
      {place.view === "files" ? (
        <Files agentId={agentId} place={place} onOpen={onOpen} />
      ) : null}
      {place.view === "commits" ? (
        <Commits
          agentId={agentId}
          selected={place.commit}
          onSelect={(commit) => {
            onOpen({ ...place, commit });
          }}
        />
      ) : null}
      {place.view === "changes" ? <Changes agentId={agentId} /> : null}
      <Storage agentId={agentId} />
    </section>
  );
}

/**
 * The footer: the git size of the repository, the last repack, and the
 * warning above the setting `repo_git_warning_mb` (TASK-66.20).
 */
function Storage({ agentId }: { agentId: string }) {
  const storage = useQuery(codeStorageQuery(agentId));
  const data = storage.data;
  if (!data) return null;
  const repack = data.repack;
  return (
    <footer className="code-footer" aria-label="Repository size">
      <p>
        Git directory: {formatBytes(data.git_bytes)}
        {repack ? (
          <>
            {" · "}
            {repack.error
              ? `last repack failed ${readableTime(repack.time)}: ${repack.error}`
              : `last repack ${readableTime(repack.time)}`}
          </>
        ) : (
          " · no repack yet"
        )}
      </p>
      {data.warning ? (
        <p className="warning-box" role="note">
          {NOTES.codeGitWarning(
            `${String(Math.round(data.warning_bytes / (1024 * 1024)))} MiB`,
          )}
        </p>
      ) : null}
    </footer>
  );
}

// ------------------------------------------------------------- files

function useCodeLevel(agentId: string, path: string): TreeLevel {
  const folder = useInfiniteQuery(codeFolderQuery(agentId, path));
  const first = folder.data?.pages[0];
  if (!first) return null;
  const dirs = first.entries
    .filter((e) => e.kind === "dir" && e.path !== null)
    .map((e) => ({ path: e.path ?? "", entries: e.entries ?? 0 }));
  const more =
    first.truncated && first.entries[first.entries.length - 1]?.kind === "dir";
  return { dirs, more };
}

function Files({
  agentId,
  place,
  onOpen,
}: {
  agentId: string;
  place: CodePlace;
  onOpen: (place: CodePlace) => void;
}) {
  const { path, file } = place;
  const folder = useInfiniteQuery(codeFolderQuery(agentId, path));
  const tree = useTreeState(path);
  const useLevel = useCallback(
    // eslint-disable-next-line react-hooks/rules-of-hooks -- the tree calls it as a hook
    (p: string) => useCodeLevel(agentId, p),
    [agentId],
  );
  const open = (next: string) => {
    onOpen({ ...place, path: next, file: null });
  };
  const openFile = (next: string) => {
    onOpen({ ...place, file: next });
  };
  const pages = folder.data?.pages;
  const head = pages?.[0];
  const entries = pages?.flatMap((p) => p.entries) ?? [];
  return (
    <>
      <Breadcrumbs path={path} rootLabel="Repository" onOpen={open} />
      <ExplorerLayout
        tree={
          <FolderTree
            rootLabel="Repository"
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
              <EmptyState>{NOTES.explorerEmptyFolder}</EmptyState>
            ) : null}
            {head && entries.length > 0 ? (
              <>
                <EntryTable
                  entries={entries}
                  selected={file}
                  onFolder={open}
                  onFile={openFile}
                />
                {head.listing_truncated ? (
                  <p className="warning-box" role="note">
                    {NOTES.codeListingCapped(head.count.toLocaleString())}
                  </p>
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
            <FilePreview
              key={file}
              agentId={agentId}
              path={file}
              onFile={openFile}
              onClose={() => {
                onOpen({ ...place, file: null });
              }}
            />
          ) : null
        }
      />
    </>
  );
}

function EntryTable({
  entries,
  selected,
  onFolder,
  onFile,
}: {
  entries: CodeEntry[];
  selected: string | null;
  onFolder: (path: string) => void;
  onFile: (path: string) => void;
}) {
  return (
    <TableWrap>
      <table className="data ws-table" aria-label="Folder contents">
        <thead>
          <tr>
            <th>Name</th>
            <th>Size</th>
          </tr>
        </thead>
        <tbody>
          {entries.map((entry, index) => (
            <tr
              key={`${index}:${entry.name}`}
              className={
                entry.path !== null && selected === entry.path
                  ? "selected"
                  : undefined
              }
            >
              <td className="ws-name">
                <EntryName entry={entry} onFolder={onFolder} onFile={onFile} />
              </td>
              <td className="ws-size">
                {entry.kind === "file"
                  ? formatBytes(entry.size)
                  : entry.kind === "dir"
                    ? `${(entry.entries ?? 0).toLocaleString()} ${entry.entries === 1 ? "entry" : "entries"}`
                    : ""}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </TableWrap>
  );
}

function EntryName({
  entry,
  onFolder,
  onFile,
}: {
  entry: CodeEntry;
  onFolder: (path: string) => void;
  onFile: (path: string) => void;
}) {
  const path = entry.path;
  if (path === null) {
    return (
      <span>
        {entry.name} <small className="help">{NOTES.codeNameNotUtf8}</small>
      </span>
    );
  }
  if (entry.kind === "dir" || entry.kind === "file") {
    return (
      <button
        type="button"
        className={`link ws-${entry.kind}`}
        title={path}
        aria-label={entry.kind === "dir" ? `Open ${path}` : `View ${path}`}
        onClick={() => {
          if (entry.kind === "dir") onFolder(path);
          else onFile(path);
        }}
      >
        {entry.name}
        {entry.kind === "dir" ? "/" : ""}
      </button>
    );
  }
  if (entry.kind === "symlink") {
    return (
      <span>
        {entry.name} <span className="badge">symlink</span>{" "}
        {entry.target != null ? (
          <button
            type="button"
            className="link"
            aria-label={`View ${path}`}
            onClick={() => {
              onFile(path);
            }}
          >
            → {entry.target || "/"}
          </button>
        ) : (
          <small className="help">{NOTES.codeLinkOutside}</small>
        )}
      </span>
    );
  }
  return (
    <span>
      {entry.name} <span className="badge">{entry.kind}</span>
    </span>
  );
}

function FilePreview({
  agentId,
  path,
  onFile,
  onClose,
}: {
  agentId: string;
  path: string;
  onFile: (path: string) => void;
  onClose: () => void;
}) {
  const file = useQuery(codeFileQuery(agentId, path));
  const data = file.data;
  return (
    <section className="ws-preview" aria-label={`File ${path}`}>
      <div className="ws-preview-head">
        <h3 className="ws-preview-title">
          <code>{baseName(path)}</code>
        </h3>
        <div className="actions">
          <button type="button" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
      <p className="help ws-preview-meta">
        <code>{path}</code>
        {data?.size !== undefined ? ` · ${formatBytes(data.size)}` : null}
      </p>
      {file.isPending ? <Loading /> : null}
      <ErrorMessage error={file.error} />
      {data?.kind === "symlink" ? (
        <p>
          {NOTES.codeSymlink}{" "}
          <button
            type="button"
            className="link"
            onClick={() => {
              onFile(data.target ?? "");
            }}
          >
            {data.target}
          </button>
        </p>
      ) : null}
      {data?.binary ? <p className="help">{NOTES.codeBinary}</p> : null}
      {data?.too_large ? <p className="help">{NOTES.codeTooLarge}</p> : null}
      {data?.content !== undefined ? (
        <SourceText path={path} text={data.content} />
      ) : null}
    </section>
  );
}

/** A text file with line numbers. The frontend has no syntax highlighter,
 * so the text shows plain. */
function SourceText({ path, text }: { path: string; text: string }) {
  const lines = text.endsWith("\n") ? text.slice(0, -1) : text;
  const count = lines === "" ? 1 : lines.split("\n").length;
  const numbers = Array.from({ length: count }, (_, i) => String(i + 1)).join(
    "\n",
  );
  return (
    <div className="code-source">
      <pre className="code-gutter" aria-hidden="true">
        {numbers}
      </pre>
      <pre className="content code-text" aria-label={`Content of ${path}`}>
        {lines}
      </pre>
    </div>
  );
}

// ------------------------------------------------------------- diffs

function diffClass(line: string): string | undefined {
  if (
    line.startsWith("diff --git") ||
    line.startsWith("+++ ") ||
    line.startsWith("--- ") ||
    line.startsWith("index ")
  )
    return "meta";
  if (line.startsWith("@@")) return "hunk";
  if (line.startsWith("+")) return "new";
  if (line.startsWith("-")) return "old";
  return undefined;
}

/** A unified diff as text, with a class for each added, removed, hunk and
 * header line. */
export function DiffText({ text, label }: { text: string; label: string }) {
  if (!text) return <p className="help">{NOTES.codeNoDiff}</p>;
  const lines = text.endsWith("\n")
    ? text.slice(0, -1).split("\n")
    : text.split("\n");
  return (
    <div className="diff code-diff">
      <pre className="content" aria-label={label}>
        {lines.map((line, i) => (
          <span key={i} className={diffClass(line)}>
            {line}
            {"\n"}
          </span>
        ))}
      </pre>
    </div>
  );
}

const STATUS_LABEL: Record<string, string> = {
  A: "added",
  M: "modified",
  D: "deleted",
  T: "type changed",
};

function FileChanges({
  files,
  label,
}: {
  files: CodeFileChange[];
  label: string;
}) {
  if (files.length === 0) return null;
  return (
    <ul className="code-files" aria-label={label}>
      {files.map((f) => (
        <li key={f.path}>
          <span className="badge">{STATUS_LABEL[f.status] ?? f.status}</span>{" "}
          <code>{f.path}</code>
        </li>
      ))}
    </ul>
  );
}

// ------------------------------------------------------------- commits

function Commits({
  agentId,
  selected,
  onSelect,
}: {
  agentId: string;
  selected: string | null;
  onSelect: (sha: string | null) => void;
}) {
  const log = useInfiniteQuery(codeCommitsQuery(agentId));
  const commits = log.data?.pages.flatMap((p) => p.commits) ?? [];
  return (
    <div className="code-commits">
      <div>
        {log.isPending ? <Loading /> : null}
        <ErrorMessage error={log.error} />
        {log.data && commits.length === 0 ? (
          <EmptyState>{NOTES.codeNoCommits}</EmptyState>
        ) : null}
        {commits.length > 0 ? (
          <TableWrap>
            <table className="data" aria-label="Commits">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Message</th>
                  <th>Author</th>
                  <th>Commit</th>
                </tr>
              </thead>
              <tbody>
                {commits.map((c) => (
                  <tr
                    key={c.id}
                    className={selected === c.id ? "selected" : undefined}
                  >
                    <td>{readableTime(c.time)}</td>
                    <td>
                      <button
                        type="button"
                        className="link"
                        aria-current={selected === c.id ? "true" : undefined}
                        onClick={() => {
                          onSelect(c.id);
                        }}
                      >
                        {c.subject || NOTES.codeNoSubject}
                      </button>
                    </td>
                    <td>{c.author.name}</td>
                    <td>
                      <code>{c.id.slice(0, 12)}</code>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        ) : null}
        {log.hasNextPage ? (
          <button
            type="button"
            disabled={log.isFetchingNextPage}
            onClick={() => void log.fetchNextPage()}
          >
            {log.isFetchingNextPage ? "Loading…" : "Load more"}
          </button>
        ) : null}
      </div>
      {selected ? (
        <CommitDetail
          key={selected}
          agentId={agentId}
          sha={selected}
          onClose={() => {
            onSelect(null);
          }}
        />
      ) : null}
    </div>
  );
}

function CommitDetail({
  agentId,
  sha,
  onClose,
}: {
  agentId: string;
  sha: string;
  onClose: () => void;
}) {
  const commit = useQuery(codeCommitQuery(agentId, sha));
  const data = commit.data;
  return (
    <section className="code-commit" aria-label={`Commit ${sha.slice(0, 12)}`}>
      <div className="ws-preview-head">
        <h3 className="ws-preview-title">
          Commit <code>{sha.slice(0, 12)}</code>
        </h3>
        <div className="actions">
          <button type="button" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
      {commit.isPending ? <Loading /> : null}
      <ErrorMessage error={commit.error} />
      {data ? (
        <>
          <p className="help">
            {data.author.name} &lt;{data.author.email}&gt; ·{" "}
            {readableTime(data.time)}
            {data.parents.length === 0 ? ` · ${NOTES.codeFirstCommit}` : null}
          </p>
          <pre className="content code-message">{data.message}</pre>
          <FileChanges files={data.files} label="Changed files" />
          <DiffText text={data.diff} label={`Diff of commit ${sha}`} />
          {data.truncated ? (
            <p className="warning-box" role="note">
              {NOTES.codeDiffCut}
            </p>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

// ------------------------------------------------------------- changes

function Changes({ agentId }: { agentId: string }) {
  const changes = useQuery(codeChangesQuery(agentId));
  const data = changes.data;
  return (
    <div className="code-changes">
      {changes.isPending ? <Loading /> : null}
      <ErrorMessage error={changes.error} />
      {data && !data.dirty ? <EmptyState>{NOTES.codeClean}</EmptyState> : null}
      {data?.dirty ? (
        <>
          <FileChanges files={data.files} label="Uncommitted files" />
          {data.refused.length > 0 ? (
            <div className="warning-box" role="note">
              <p>{NOTES.codeRefused}</p>
              <ul aria-label="Refused files">
                {data.refused.map((r) => (
                  <li key={r.path}>
                    <code>{r.path}</code> ({r.reason})
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          {data.too_many_files ? (
            <p className="warning-box" role="note">
              {NOTES.codeTooManyFiles(data.file_count ?? data.files.length)}
            </p>
          ) : (
            <DiffText text={data.diff} label="Diff against HEAD" />
          )}
          {data.truncated ? (
            <p className="warning-box" role="note">
              {NOTES.codeDiffCut}
            </p>
          ) : null}
        </>
      ) : null}
    </div>
  );
}
