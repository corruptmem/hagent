import { isValidElement, type ReactElement, type ReactNode } from "react";
import { FENCE, safeUrl } from "./markdownText";

/**
 * A safe Markdown renderer for agent replies (task-44).
 *
 * It turns a subset of Markdown into React elements: paragraphs, line
 * breaks, headings, lists, block quotes, code blocks, tables, rules,
 * emphasis, inline code and links. It never writes HTML: React escapes
 * each text, so raw HTML in a reply shows as text. A link opens only an
 * `http:`, `https:` or `mailto:` address. Any other link shows its text
 * only.
 */
export function Markdown({ text }: { text: string }) {
  return <div className="markdown">{blocks(splitLines(text), "b")}</div>;
}

const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
const RULE = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
const QUOTE = /^\s{0,3}>\s?/;
const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const TABLE_SEP = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;

function splitLines(text: string): string[] {
  return text.replace(/\r\n?/g, "\n").split("\n");
}

function isBlank(line: string): boolean {
  return line.trim() === "";
}

function isTableStart(lines: string[], i: number): boolean {
  const line = lines[i] ?? "";
  const next = lines[i + 1];
  return line.includes("|") && next != null && TABLE_SEP.test(next);
}

/** True when the line starts a block other than a paragraph. */
function startsBlock(lines: string[], i: number): boolean {
  const line = lines[i] ?? "";
  return (
    FENCE.test(line) ||
    HEADING.test(line) ||
    RULE.test(line) ||
    QUOTE.test(line) ||
    ITEM.test(line) ||
    isTableStart(lines, i)
  );
}

function blocks(lines: string[], prefix: string): ReactNode[] {
  const out: ReactNode[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i] ?? "";
    const key = `${prefix}${String(out.length)}`;
    if (isBlank(line)) {
      i += 1;
      continue;
    }
    const fence = FENCE.exec(line);
    if (fence) {
      const mark = fence[1] ?? "```";
      const lang = line.slice(line.indexOf(mark) + mark.length).trim();
      const body: string[] = [];
      i += 1;
      while (i < lines.length) {
        const l = lines[i] ?? "";
        const close = FENCE.exec(l);
        if (
          close?.[1] &&
          close[1][0] === mark[0] &&
          close[1].length >= mark.length &&
          l.trim() === close[1]
        ) {
          i += 1;
          break;
        }
        body.push(l);
        i += 1;
      }
      out.push(
        <pre key={key} className="md-code">
          <code data-lang={lang || undefined}>{body.join("\n")}</code>
        </pre>,
      );
      continue;
    }
    const heading = HEADING.exec(line);
    if (heading) {
      // The chat sits below the page and tab headings, so a reply heading
      // starts at level 3.
      const level = Math.min(6, (heading[1] ?? "#").length + 2);
      const content = inline(heading[2] ?? "", key);
      out.push(
        level === 3 ? (
          <h3 key={key}>{content}</h3>
        ) : level === 4 ? (
          <h4 key={key}>{content}</h4>
        ) : level === 5 ? (
          <h5 key={key}>{content}</h5>
        ) : (
          <h6 key={key}>{content}</h6>
        ),
      );
      i += 1;
      continue;
    }
    if (RULE.test(line)) {
      out.push(<hr key={key} />);
      i += 1;
      continue;
    }
    if (QUOTE.test(line)) {
      const body: string[] = [];
      while (i < lines.length && QUOTE.test(lines[i] ?? "")) {
        body.push((lines[i] ?? "").replace(QUOTE, ""));
        i += 1;
      }
      out.push(<blockquote key={key}>{blocks(body, `${key}q`)}</blockquote>);
      continue;
    }
    if (ITEM.test(line)) {
      const [node, next] = list(lines, i, key);
      out.push(node);
      i = next;
      continue;
    }
    if (isTableStart(lines, i)) {
      const [node, next] = table(lines, i, key);
      out.push(node);
      i = next;
      continue;
    }
    const para: string[] = [];
    while (i < lines.length) {
      const l = lines[i] ?? "";
      if (isBlank(l) || (para.length > 0 && startsBlock(lines, i))) break;
      para.push(l.trim());
      i += 1;
    }
    out.push(<p key={key}>{withBreaks(para, key)}</p>);
  }
  return out;
}

/** The lines of a paragraph, with a line break between them. */
function withBreaks(lines: string[], key: string): ReactNode[] {
  const out: ReactNode[] = [];
  lines.forEach((l, n) => {
    if (n > 0) out.push(<br key={`${key}br${String(n)}`} />);
    out.push(...inline(l, `${key}l${String(n)}`));
  });
  return out;
}

function list(
  lines: string[],
  start: number,
  key: string,
): [ReactNode, number] {
  const first = ITEM.exec(lines[start] ?? "");
  const indent = (first?.[1] ?? "").length;
  const ordered = /\d/.test(first?.[2] ?? "");
  const startAt = ordered ? Number.parseInt(first?.[2] ?? "1", 10) : 1;
  const items: string[][] = [];
  let loose = false;
  let i = start;
  while (i < lines.length) {
    const line = lines[i] ?? "";
    const item = ITEM.exec(line);
    if (
      item &&
      (item[1] ?? "").length === indent &&
      /\d/.test(item[2] ?? "") === ordered
    ) {
      items.push([item[3] ?? ""]);
      i += 1;
      continue;
    }
    const current = items.at(-1);
    if (!current) break;
    if (isBlank(line)) {
      // A blank line ends the list unless an indented line follows.
      const next = lines[i + 1];
      if (next != null && leading(next) > indent && !isBlank(next)) {
        current.push("");
        loose = true;
        i += 1;
        continue;
      }
      break;
    }
    if (leading(line) > indent) {
      current.push(line.slice(Math.min(leading(line), indent + 2)));
      i += 1;
      continue;
    }
    if (startsBlock(lines, i)) break;
    // A lazy continuation line of the item text.
    current.push(line.trim());
    i += 1;
  }
  const children = items.map((body, n) => {
    const itemKey = `${key}i${String(n)}`;
    const content = blocks(body, itemKey);
    // A tight item shows its text without a paragraph.
    const shown = loose
      ? content
      : content.map((node) =>
          isElement(node) && node.type === "p" ? (
            <span key={node.key}>{node.props.children}</span>
          ) : (
            node
          ),
        );
    return <li key={itemKey}>{shown}</li>;
  });
  const node = ordered ? (
    <ol key={key} start={startAt === 1 ? undefined : startAt}>
      {children}
    </ol>
  ) : (
    <ul key={key}>{children}</ul>
  );
  return [node, i];
}

function isElement(node: ReactNode): node is ReactElement<{
  children?: ReactNode;
}> {
  return isValidElement(node);
}

function leading(line: string): number {
  return line.length - line.trimStart().length;
}

function cells(line: string): string[] {
  let row = line.trim();
  if (row.startsWith("|")) row = row.slice(1);
  if (row.endsWith("|") && !row.endsWith("\\|")) row = row.slice(0, -1);
  return row.split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, "|"));
}

function table(
  lines: string[],
  start: number,
  key: string,
): [ReactNode, number] {
  const head = cells(lines[start] ?? "");
  const align = cells(lines[start + 1] ?? "").map((c) =>
    c.startsWith(":") && c.endsWith(":")
      ? "center"
      : c.endsWith(":")
        ? "right"
        : undefined,
  );
  const rows: string[][] = [];
  let i = start + 2;
  while (i < lines.length && (lines[i] ?? "").includes("|")) {
    if (isBlank(lines[i] ?? "")) break;
    rows.push(cells(lines[i] ?? ""));
    i += 1;
  }
  const node = (
    <div key={key} className="md-table">
      <table>
        <thead>
          <tr>
            {head.map((c, n) => (
              <th key={n} style={{ textAlign: align[n] }}>
                {inline(c, `${key}h${String(n)}`)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, r) => (
            <tr key={r}>
              {head.map((_, n) => (
                <td key={n} style={{ textAlign: align[n] }}>
                  {inline(row[n] ?? "", `${key}r${String(r)}c${String(n)}`)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
  return [node, i];
}

const ESCAPABLE = "\\`*_{}[]()#+-.!|~<>";
const LINK = /^\[([^\]\n]+)\]\(\s*<?([^\s<>()]+)>?(?:\s+"[^"]*")?\s*\)/;
const AUTOLINK = /^<((?:https?:\/\/|mailto:)[^\s<>]+)>/i;
const BARE_URL = /^https?:\/\/[^\s<>]*[^\s<>.,;:!?'")\]]/i;

/** The inline content of one line or cell. */
function inline(text: string, key: string): ReactNode[] {
  const out: ReactNode[] = [];
  let plain = "";
  let i = 0;
  const flush = () => {
    if (plain) out.push(plain);
    plain = "";
  };
  const push = (node: ReactNode) => {
    flush();
    out.push(node);
  };
  const next = () => `${key}.${String(out.length)}`;
  while (i < text.length) {
    const ch = text[i] ?? "";
    const rest = text.slice(i);
    if (ch === "\\" && ESCAPABLE.includes(text[i + 1] ?? " ")) {
      plain += text[i + 1] ?? "";
      i += 2;
      continue;
    }
    if (ch === "`") {
      const run = /^`+/.exec(rest)?.[0] ?? "`";
      const end = text.indexOf(run, i + run.length);
      if (end > i) {
        const code = text.slice(i + run.length, end);
        push(<code key={next()}>{code.trim() || code}</code>);
        i = end + run.length;
        continue;
      }
      plain += run;
      i += run.length;
      continue;
    }
    if (ch === "[") {
      const link = LINK.exec(rest);
      if (link) {
        const label = inline(link[1] ?? "", next());
        const url = link[2] ?? "";
        push(
          safeUrl(url) ? (
            <a
              key={next()}
              href={url}
              target="_blank"
              rel="noopener noreferrer"
            >
              {label}
            </a>
          ) : (
            <span key={next()}>{label}</span>
          ),
        );
        i += link[0].length;
        continue;
      }
    }
    if (ch === "<") {
      const auto = AUTOLINK.exec(rest);
      if (auto?.[1] && safeUrl(auto[1])) {
        push(
          <a
            key={next()}
            href={auto[1]}
            target="_blank"
            rel="noopener noreferrer"
          >
            {auto[1]}
          </a>,
        );
        i += auto[0].length;
        continue;
      }
    }
    if ((ch === "h" || ch === "H") && !/\w/.test(text[i - 1] ?? "")) {
      const bare = BARE_URL.exec(rest);
      if (bare && safeUrl(bare[0])) {
        push(
          <a
            key={next()}
            href={bare[0]}
            target="_blank"
            rel="noopener noreferrer"
          >
            {bare[0]}
          </a>,
        );
        i += bare[0].length;
        continue;
      }
    }
    const emphasis = delimited(text, i);
    if (emphasis) {
      const [kind, inner, length] = emphasis;
      const children = inline(inner, next());
      push(
        kind === "strong" ? (
          <strong key={next()}>{children}</strong>
        ) : kind === "em" ? (
          <em key={next()}>{children}</em>
        ) : (
          <del key={next()}>{children}</del>
        ),
      );
      i += length;
      continue;
    }
    plain += ch;
    i += 1;
  }
  flush();
  return out;
}

/**
 * The emphasis that starts at `i`: its kind, its inner text and its whole
 * length, or null. An underscore inside a word (snake_case) is text.
 */
function delimited(
  text: string,
  i: number,
): ["strong" | "em" | "del", string, number] | null {
  for (const [mark, kind] of [
    ["**", "strong"],
    ["__", "strong"],
    ["~~", "del"],
    ["*", "em"],
    ["_", "em"],
  ] as const) {
    if (!text.startsWith(mark, i)) continue;
    const start = i + mark.length;
    const first = text[start] ?? "";
    if (first === "" || /\s/.test(first)) continue;
    if (mark[0] === "_" && /\w/.test(text[i - 1] ?? "")) continue;
    let end = text.indexOf(mark, start + 1);
    while (end > 0) {
      const before = text[end - 1] ?? "";
      const after = text[end + mark.length] ?? "";
      const okBefore = !/\s/.test(before);
      const okAfter = mark[0] !== "_" || !/\w/.test(after);
      // A single mark must not be the start of a double mark.
      const single = mark.length === 1 && after === mark;
      if (okBefore && okAfter && !single) break;
      end = text.indexOf(mark, end + 1);
    }
    if (end > start) {
      return [kind, text.slice(start, end), end + mark.length - i];
    }
  }
  return null;
}
