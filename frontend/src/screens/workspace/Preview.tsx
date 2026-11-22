import { useInfiniteQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { api } from "../../api/client";
import { workspaceFileQuery } from "../../api/queries";
import { Explain } from "../../components/Explain";
import { formatBytes } from "../../components/format";
import { ErrorMessage, Loading } from "../../components/ui";
import { NOTES } from "../../help";
import { MAX_COLUMNS, parseCsv, wholeLines } from "./csv";
import { JsonTree } from "./JsonTree";
import { Markdown } from "../../components/Markdown";
import { baseName, previewKind, type PreviewKind } from "./paths";

/** The most CSV rows that the preview table shows. */
export const CSV_ROW_CAP = 500;
/** Above this file size in bytes, Markdown shows as plain text. */
export const MARKDOWN_MAX_BYTES = 65_536;

type View = "formatted" | "plain";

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
  const [view, setView] = useState<View>("formatted");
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
            <div
              className="ws-view"
              role="radiogroup"
              aria-label="Preview view"
            >
              {(["formatted", "plain"] as const).map((v) => (
                <label key={v}>
                  <input
                    type="radio"
                    name="ws-view"
                    checked={view === v}
                    onChange={() => {
                      setView(v);
                    }}
                  />
                  {v === "formatted" ? "Formatted" : "Plain text"}
                </label>
              ))}
            </div>
          ) : null}
          <Body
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

function Body({
  kind,
  text,
  size,
  complete,
}: {
  kind: PreviewKind;
  text: string;
  size: number;
  complete: boolean;
}) {
  if (kind === "markdown") {
    if (size > MARKDOWN_MAX_BYTES || text.length > MARKDOWN_MAX_BYTES)
      return (
        <>
          <p className="help">{NOTES.workspaceMarkdownLarge}</p>
          <pre className="ws-text">{text}</pre>
        </>
      );
    return <Markdown text={text} softBreaks className="ws-md" />;
  }
  if (kind === "json") return <JsonBody text={text} complete={complete} />;
  if (kind === "csv")
    return <CsvBody text={complete ? text : wholeLines(text)} />;
  return <pre className="ws-text">{text}</pre>;
}

function JsonBody({ text, complete }: { text: string; complete: boolean }) {
  const parsed = useMemo((): { ok: true; value: unknown } | { ok: false } => {
    if (!complete) return { ok: false };
    try {
      return { ok: true, value: JSON.parse(text) as unknown };
    } catch {
      return { ok: false };
    }
  }, [text, complete]);
  if (parsed.ok) return <JsonTree value={parsed.value} />;
  return (
    <>
      <p className="help">
        {complete ? NOTES.workspaceJsonInvalid : NOTES.workspaceJsonPartial}
      </p>
      <pre className="ws-text">{text}</pre>
    </>
  );
}

function CsvBody({ text }: { text: string }) {
  const table = useMemo(() => parseCsv(text, CSV_ROW_CAP + 1), [text]);
  const [head, ...rows] = table.rows;
  if (!head) return <pre className="ws-text">{text}</pre>;
  return (
    <>
      <div className="ws-csv">
        <table className="data" aria-label="CSV rows">
          <thead>
            <tr>
              {head.map((cell, i) => (
                <th key={i}>{cell}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, r) => (
              <tr key={r}>
                {row.map((cell, i) => (
                  <td key={i}>{cell}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {table.more ? (
        <p className="help">{NOTES.workspaceCsvCap(String(CSV_ROW_CAP))}</p>
      ) : null}
      {table.wide ? (
        <p className="help">{NOTES.workspaceCsvWide(String(MAX_COLUMNS))}</p>
      ) : null}
    </>
  );
}
