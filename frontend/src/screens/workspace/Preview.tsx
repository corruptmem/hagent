import { useInfiniteQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { api } from "../../api/client";
import { workspaceFileQuery } from "../../api/queries";
import { Explain } from "../../components/Explain";
import { formatBytes } from "../../components/format";
import { ErrorMessage, Loading } from "../../components/ui";
import { NOTES } from "../../help";
import {
  FileBody,
  ViewToggle,
  type PreviewView,
} from "../../components/explorer/FileBody";
import {
  baseName,
  previewKind,
  type PreviewKind,
} from "../../components/explorer/paths";

/**
 * The preview of one workspace file (task-45): text, Markdown, JSON with
 * folding nodes and CSV as a table. A large file loads in parts. A binary
 * file shows its size and type with a download link.
 */
export function Preview({
  agentId,
  path,
  onDelete,
  onClose,
}: {
  agentId: string;
  path: string;
  onDelete: (path: string) => void;
  onClose: () => void;
}) {
  const file = useInfiniteQuery(workspaceFileQuery(agentId, path));
  const [view, setView] = useState<PreviewView>("formatted");
  const [copy, setCopy] = useState<"idle" | "copied" | "failed">("idle");
  const pages = file.data?.pages;
  const first = pages?.[0];
  const text = useMemo(
    () => (pages ? pages.map((p) => p.content ?? "").join("") : ""),
    [pages],
  );
  const last = pages?.[pages.length - 1];
  const loaded = last ? last.offset + last.length : 0;
  const complete = last ? !last.truncated : false;
  const binary = pages?.some((p) => p.binary) ?? false;
  const kind: PreviewKind = first
    ? previewKind(path, first.content_type)
    : "text";

  const copyPath = async () => {
    try {
      await navigator.clipboard.writeText(path);
      setCopy("copied");
    } catch {
      setCopy("failed");
    }
  };

  return (
    <section className="ws-preview" aria-label={`Preview of ${path}`}>
      <div className="ws-preview-head">
        <h3 className="ws-preview-title">
          <code>{baseName(path)}</code>
        </h3>
        <div className="actions">
          <a
            className="button"
            href={api.workspaceDownloadUrl(agentId, path)}
            download={baseName(path)}
          >
            Download
          </a>
          <button type="button" onClick={() => void copyPath()}>
            Copy path
          </button>
          <button
            type="button"
            className="danger"
            onClick={() => {
              onDelete(path);
            }}
          >
            Delete
          </button>
          <button type="button" onClick={onClose}>
            Close
          </button>
          <Explain term="workspace.preview" />
        </div>
      </div>
      <p className="help ws-preview-meta">
        <code>{path}</code>
        {first ? ` · ${formatBytes(first.size)} · ${first.content_type}` : null}
      </p>
      <div role="status" className="help">
        {copy === "copied" ? NOTES.workspaceCopied(path) : null}
        {copy === "failed" ? NOTES.workspaceCopyFailed : null}
      </div>
      {copy === "failed" ? (
        <input
          className="ws-copy-field"
          readOnly
          value={path}
          aria-label="Workspace path"
          onFocus={(event) => {
            event.currentTarget.select();
          }}
        />
      ) : null}
      {file.isPending ? <Loading /> : null}
      <ErrorMessage error={file.error} />
      {first && binary ? (
        <p className="ws-binary">{NOTES.workspaceBinary}</p>
      ) : null}
      {first && !binary ? (
        <>
          {kind !== "text" ? (
            <ViewToggle name="ws-view" view={view} onChange={setView} />
          ) : null}
          <FileBody
            kind={view === "plain" ? "text" : kind}
            text={text}
            size={first.size}
            complete={complete}
          />
          {!complete ? (
            <div className="ws-more">
              <p className="help">
                {NOTES.workspacePartial(
                  `${formatBytes(loaded)} of ${formatBytes(first.size)}`,
                )}
              </p>
              <button
                type="button"
                disabled={file.isFetchingNextPage}
                aria-busy={file.isFetchingNextPage}
                onClick={() => void file.fetchNextPage()}
              >
                Load more
              </button>
            </div>
          ) : null}
        </>
      ) : null}
    </section>
  );
}
