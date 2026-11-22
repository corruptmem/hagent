import { useMemo } from "react";
import { NOTES } from "../../help";
import { Markdown } from "../Markdown";
import { MAX_COLUMNS, parseCsv, wholeLines } from "./csv";
import { JsonTree } from "./JsonTree";
import type { PreviewKind } from "./paths";

// The text renderers of the explorer preview (task-45, task-49). The
// content is agent-written, so each renderer builds React elements only
// and caps its work: Markdown above MARKDOWN_MAX_BYTES and CSV rows above
// CSV_ROW_CAP show as plain text or a note.

/** The most CSV rows that the preview table shows. */
export const CSV_ROW_CAP = 500;
/** Above this size in bytes, Markdown shows as plain text. */
export const MARKDOWN_MAX_BYTES = 65_536;

export type PreviewView = "formatted" | "plain";

/** The "Formatted" and "Plain text" choice of a preview. */
export function ViewToggle({
  name,
  view,
  onChange,
}: {
  name: string;
  view: PreviewView;
  onChange: (view: PreviewView) => void;
}) {
  return (
    <div className="ws-view" role="radiogroup" aria-label="Preview view">
      {(["formatted", "plain"] as const).map((v) => (
        <label key={v}>
          <input
            type="radio"
            name={name}
            checked={view === v}
            onChange={() => {
              onChange(v);
            }}
          />
          {v === "formatted" ? "Formatted" : "Plain text"}
        </label>
      ))}
    </div>
  );
}

/**
 * The text of a file in its format. `complete` is false while only the
 * start of the file has loaded.
 */
export function FileBody({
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
          <p className="help">{NOTES.explorerMarkdownLarge}</p>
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
        {complete ? NOTES.explorerJsonInvalid : NOTES.explorerJsonPartial}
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
        <p className="help">{NOTES.explorerCsvCap(String(CSV_ROW_CAP))}</p>
      ) : null}
      {table.wide ? (
        <p className="help">{NOTES.explorerCsvWide(String(MAX_COLUMNS))}</p>
      ) : null}
    </>
  );
}
