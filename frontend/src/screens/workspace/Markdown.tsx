import { useMemo, type ReactNode } from "react";

// A small Markdown renderer for the workspace preview (task-45). Sandbox
// code can write any file, so it builds React elements only and never
// injects HTML. It knows headings, paragraphs, lists, block quotes, code
// blocks, tables, rules, and inline code, bold, italic and links. Raw
// HTML stays text. A link opens only for http and https addresses.
//
// Each token has a length limit and no line break, so a failed match
// stops early and a long line costs linear time. Block quotes nest at most
// MAX_DEPTH levels; deeper text shows as plain text.

/** The deepest nesting of block quotes that the renderer formats. */
export const MAX_DEPTH = 10;

const INLINE =
  /(`[^`\n]{1,500}`)|(\*\*[^*\n]{1,500}\*\*|__[^_\n]{1,500}__)|(\*[^*\s][^*\n]{0,500}\*|_[^_\s][^_\n]{0,500}_)|(\[[^\]\n]{1,300}\]\([^)\s]{1,2000}\))/g;

function inline(text: string, key: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let index = 0;
  for (const match of text.matchAll(INLINE)) {
    const start = match.index;
    if (start > last) out.push(text.slice(last, start));
    const token = match[0];
    const id = `${key}-${index}`;
    index += 1;
    if (match[1]) {
      out.push(<code key={id}>{token.slice(1, -1)}</code>);
    } else if (match[2]) {
      out.push(<strong key={id}>{inline(token.slice(2, -2), id)}</strong>);
    } else if (match[3]) {
      out.push(<em key={id}>{inline(token.slice(1, -1), id)}</em>);
    } else {
      const cut = token.indexOf("](");
      const label = token.slice(1, cut);
      const href = token.slice(cut + 2, -1);
      out.push(
        /^https?:\/\//i.test(href) ? (
          <a key={id} href={href} target="_blank" rel="noopener noreferrer">
            {inline(label, id)}
          </a>
        ) : (
          <span key={id}>{inline(label, id)}</span>
        ),
      );
    }
    last = start + token.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

const HEADING = /^(#{1,6})\s+(.*)$/;
const RULE = /^(\*\s*){3,}$|^(-\s*){3,}$|^(_\s*){3,}$/;
const BULLET = /^\s*[-*+]\s+(.*)$/;
const NUMBERED = /^\s*\d+[.)]\s+(.*)$/;

/** True for the line below a table header, for example "|---|:-:|". */
function isTableSep(line: string): boolean {
  return line.includes("-") && line.includes("|") && /^[\s|:-]+$/.test(line);
}

function cells(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((c) => c.trim());
}

/** Markdown text as React elements. The parse runs once for each text. */
export function Markdown({ text }: { text: string }) {
  const blocks = useMemo(() => parse(text, 0), [text]);
  return <div className="ws-md">{blocks}</div>;
}

function parse(text: string, depth: number): ReactNode[] {
  const lines = text.split(/\r?\n/);
  const blocks: ReactNode[] = [];
  let index = 0;
  const key = () => `b${blocks.length}`;
  while (index < lines.length) {
    const line = lines[index] ?? "";
    if (line.trim() === "") {
      index += 1;
      continue;
    }
    if (line.trimStart().startsWith("```")) {
      const code: string[] = [];
      index += 1;
      while (
        index < lines.length &&
        !(lines[index] ?? "").trimStart().startsWith("```")
      ) {
        code.push(lines[index] ?? "");
        index += 1;
      }
      index += 1;
      blocks.push(
        <pre key={key()} className="ws-md-code">
          <code>{code.join("\n")}</code>
        </pre>,
      );
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      const level = Math.min((heading[1] ?? "#").length + 2, 6);
      const Tag = `h${level}` as "h3" | "h4" | "h5" | "h6";
      blocks.push(<Tag key={key()}>{inline(heading[2] ?? "", key())}</Tag>);
      index += 1;
      continue;
    }
    if (RULE.test(line.trim())) {
      blocks.push(<hr key={key()} />);
      index += 1;
      continue;
    }
    if (line.trimStart().startsWith(">")) {
      const quote: string[] = [];
      while (
        index < lines.length &&
        (lines[index] ?? "").trimStart().startsWith(">")
      ) {
        quote.push((lines[index] ?? "").trimStart().replace(/^>\s?/, ""));
        index += 1;
      }
      blocks.push(
        <blockquote key={key()}>
          {depth + 1 < MAX_DEPTH ? (
            parse(quote.join("\n"), depth + 1)
          ) : (
            <pre className="ws-text">{quote.join("\n")}</pre>
          )}
        </blockquote>,
      );
      continue;
    }
    if (line.includes("|") && isTableSep(lines[index + 1] ?? "")) {
      const head = cells(line);
      const body: string[][] = [];
      index += 2;
      while (index < lines.length && (lines[index] ?? "").includes("|")) {
        body.push(cells(lines[index] ?? ""));
        index += 1;
      }
      const id = key();
      blocks.push(
        <div key={id} className="ws-md-table">
          <table className="data">
            <thead>
              <tr>
                {head.map((c, i) => (
                  <th key={i}>{inline(c, `${id}h${i}`)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {body.map((row, r) => (
                <tr key={r}>
                  {row.map((c, i) => (
                    <td key={i}>{inline(c, `${id}r${r}c${i}`)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      continue;
    }
    const list = BULLET.test(line)
      ? BULLET
      : NUMBERED.test(line)
        ? NUMBERED
        : null;
    if (list) {
      const items: string[] = [];
      while (index < lines.length) {
        const match = list.exec(lines[index] ?? "");
        if (!match) break;
        items.push(match[1] ?? "");
        index += 1;
      }
      const id = key();
      const children = items.map((item, i) => (
        <li key={i}>{inline(item, `${id}-${i}`)}</li>
      ));
      blocks.push(
        list === BULLET ? (
          <ul key={id}>{children}</ul>
        ) : (
          <ol key={id}>{children}</ol>
        ),
      );
      continue;
    }
    const para: string[] = [];
    while (index < lines.length) {
      const next = lines[index] ?? "";
      if (
        next.trim() === "" ||
        HEADING.test(next) ||
        next.trimStart().startsWith("```") ||
        next.trimStart().startsWith(">") ||
        BULLET.test(next) ||
        NUMBERED.test(next)
      )
        break;
      para.push(next);
      index += 1;
    }
    blocks.push(<p key={key()}>{inline(para.join(" "), key())}</p>);
  }
  return blocks;
}
