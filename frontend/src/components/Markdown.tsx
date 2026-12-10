import {
  Component,
  isValidElement,
  use,
  useMemo,
  type ReactElement,
  type ReactNode,
} from "react";
import { FENCE, safeUrl } from "./markdownText";
import { COMMAND_WORD, MarkdownCommands } from "./markdownCommands";

/**
 * The safe Markdown renderer of the UI (task-44): agent replies in the
 * chat and the Markdown preview of the workspace.
 *
 * It turns a subset of Markdown into React elements: paragraphs, line
 * breaks, headings, lists, block quotes, code blocks, tables, rules,
 * emphasis, inline code and links. It never writes HTML: React escapes
 * each text, so raw HTML in a reply shows as text. A link opens only an
 * `http:`, `https:` or `mailto:` address. Any other link shows its text
 * only.
 *
 * The input can come from a model or from sandbox code, so each step has
 * a bound: each inline token has a length limit and stays on one line,
 * block quotes and lists nest at most `MAX_DEPTH` levels, and a text
 * longer than `MAX_MARKDOWN` shows as plain text. The parse runs once
 * for each text. A render error shows the text as plain text.
 */
export function Markdown({
  text,
  softBreaks = false,
  className,
}: {
  text: string;
  /**
   * Join the lines of a paragraph with a space, as standard Markdown
   * does (the workspace preview). By default each line break stays, as
   * a chat reply expects.
   */
  softBreaks?: boolean;
  /** An extra class name on the root element. */
  className?: string;
}) {
  const root = className ? `markdown ${className}` : "markdown";
  return (
    <MarkdownBoundary text={text} className={root}>
      <Rendered text={text} softBreaks={softBreaks} className={root} />
    </MarkdownBoundary>
  );
}

function Rendered({
  text,
  softBreaks,
  className,
}: {
  text: string;
  softBreaks: boolean;
  className: string;
}) {
  const content = useMemo(
    () =>
      text.length > MAX_MARKDOWN ? (
        <PlainText text={text} />
      ) : (
        blocks(splitLines(text), "b", 0, softBreaks)
      ),
    [text, softBreaks],
  );
  return <div className={className}>{content}</div>;
}

/**
 * A `/word` of the text (TASK-210.22). With `MarkdownCommands` around the
 * text and a known word, it is a button that opens a view. Else it is
 * text.
 */
function CommandWord({ name }: { name: string }) {
  const commands = use(MarkdownCommands);
  const title = commands?.titles.get(name);
  if (!commands || title === undefined) return <>/{name}</>;
  return (
    <button
      type="button"
      className="md-command"
      title={`Open ${title}`}
      onClick={() => {
        commands.onOpen(name);
      }}
    >
      /{name}
    </button>
  );
}

/** A text with no Markdown: only its `/word` commands are links. */
export function CommandText({ text }: { text: string }) {
  const out: ReactNode[] = [];
  let from = 0;
  for (let i = text.indexOf("/"); i >= 0; i = text.indexOf("/", i + 1)) {
    const name = commandAt(text, i);
    if (!name) continue;
    out.push(text.slice(from, i), <CommandWord key={i} name={name} />);
    from = i + 1 + name.length;
  }
  return (
    <>
      {out}
      {text.slice(from)}
    </>
  );
}

/** The command word at the slash at `i`, or null: a path, a part of a word
 * and an address are no command. */
function commandAt(text: string, i: number): string | null {
  if (!/^$|[\s("'“‘,;—–]/.test(text[i - 1] ?? "")) return null;
  return at(COMMAND_WORD, text, i)?.[1] ?? null;
}

function PlainText({ text }: { text: string }) {
  return <pre className="md-plain">{text}</pre>;
}

/** Shows the text as plain text when the Markdown render fails. */
export class MarkdownBoundary extends Component<
  { text: string; className?: string; children: ReactNode },
  { failed: string | null }
> {
  state: { failed: string | null } = { failed: null };

  static getDerivedStateFromError(): { failed: string } {
    return { failed: "" };
  }

  static getDerivedStateFromProps(
    props: { text: string },
    state: { failed: string | null },
  ): { failed: string | null } | null {
    // A new text gets a new try.
    return state.failed === "" ? { failed: props.text } : null;
  }

  componentDidUpdate(prev: { text: string }) {
    if (this.state.failed != null && prev.text !== this.props.text) {
      this.setState({ failed: null });
    }
  }

  render() {
    if (this.state.failed != null) {
      return (
        <div className={this.props.className ?? "markdown"}>
          <PlainText text={this.props.text} />
        </div>
      );
    }
    return this.props.children;
  }
}

/** The deepest nesting of block quotes and lists that is formatted. */
export const MAX_DEPTH = 10;
/** A longer text (64 KiB) shows as plain text. */
export const MAX_MARKDOWN = 64 * 1024;
/** The longest inline token (emphasis, code span, link label). */
const MAX_TOKEN = 500;

// Each pattern is linear: no two parts can match the same characters.
const HEADING = /^ {0,3}(#{1,6})(?:[ \t]+(.*))?$/;
const QUOTE = /^ {0,3}>[ \t]?/;
const ITEM = /^([ \t]*)([-*+]|\d{1,9}[.)])[ \t]+(.*)$/;

/** The text of a heading without its closing "#" marks. */
function headingText(raw: string): string {
  let end = raw.length;
  while (end > 0 && /\s/.test(raw[end - 1] ?? "")) end -= 1;
  let hash = end;
  while (hash > 0 && raw[hash - 1] === "#") hash -= 1;
  if (hash < end && (hash === 0 || /\s/.test(raw[hash - 1] ?? ""))) {
    end = hash;
  }
  return raw.slice(0, end).trim();
}

/** True for a thematic break: three or more "-", "*" or "_". */
function isRule(line: string): boolean {
  if (leading(line) > 3) return false;
  const marks = line.replace(/[ \t]/g, "");
  if (marks.length < 3) return false;
  const mark = marks[0] ?? "";
  if (!"-*_".includes(mark)) return false;
  for (const ch of marks) if (ch !== mark) return false;
  return true;
}

/** True for the line below a table header, for example "|---|:-:|". */
function isTableSep(line: string): boolean {
  if (!line.includes("-")) return false;
  for (const ch of line) {
    if (!" \t|:-".includes(ch)) return false;
  }
  return line.includes("|") || /^[ \t]*:?-+:?[ \t]*$/.test(line);
}

function splitLines(text: string): string[] {
  return text.replace(/\r\n?/g, "\n").split("\n");
}

function isBlank(line: string): boolean {
  return line.trim() === "";
}

function isTableStart(lines: string[], i: number): boolean {
  const line = lines[i] ?? "";
  const next = lines[i + 1];
  return line.includes("|") && next != null && isTableSep(next);
}

/** True when the line starts a block other than a paragraph. */
function startsBlock(lines: string[], i: number): boolean {
  const line = lines[i] ?? "";
  return (
    FENCE.test(line) ||
    HEADING.test(line) ||
    isRule(line) ||
    QUOTE.test(line) ||
    ITEM.test(line) ||
    isTableStart(lines, i)
  );
}

function blocks(
  lines: string[],
  prefix: string,
  depth: number,
  soft: boolean,
): ReactNode[] {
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
      const content = inline(headingText(heading[2] ?? ""), key);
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
    if (isRule(line)) {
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
      out.push(
        <blockquote key={key}>
          {depth + 1 < MAX_DEPTH ? (
            blocks(body, `${key}q`, depth + 1, soft)
          ) : (
            <PlainText text={body.join("\n")} />
          )}
        </blockquote>,
      );
      continue;
    }
    if (ITEM.test(line)) {
      const [node, next] = list(lines, i, key, depth, soft);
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
    out.push(<p key={key}>{withBreaks(para, key, soft)}</p>);
  }
  return out;
}

/** The lines of a paragraph, with a line break (or a space) between. */
function withBreaks(lines: string[], key: string, soft: boolean): ReactNode[] {
  const out: ReactNode[] = [];
  lines.forEach((l, n) => {
    if (n > 0) out.push(soft ? " " : <br key={`${key}br${String(n)}`} />);
    out.push(...inline(l, `${key}l${String(n)}`));
  });
  return out;
}

function list(
  lines: string[],
  start: number,
  key: string,
  depth: number,
  soft: boolean,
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
    const content =
      depth + 1 < MAX_DEPTH
        ? blocks(body, itemKey, depth + 1, soft)
        : [<PlainText key="t" text={body.join("\n")} />];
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
const LINK =
  /\[([^\]\n]{1,300})\]\([ \t]*<?([^\s<>()]{1,2000})>?(?:[ \t]+"[^"\n]{0,300}")?[ \t]*\)/y;
const AUTOLINK = /<((?:https?:\/\/|mailto:)[^\s<>]{1,2000})>/iy;
const BARE_URL = /https?:\/\/[^\s<>]{0,2000}[^\s<>.,;:!?'")\]]/iy;
const ENTITY = /&(lt|gt|amp|quot|apos|#39);/y;
const ENTITIES: Record<string, string> = {
  lt: "<",
  gt: ">",
  amp: "&",
  quot: '"',
  apos: "'",
  "#39": "'",
};

/** Match a sticky pattern at `i`, or null. */
function at(pattern: RegExp, text: string, i: number): RegExpExecArray | null {
  pattern.lastIndex = i;
  return pattern.exec(text);
}

/**
 * The inline content of one line or cell. It scans the line once. Each
 * token search looks at most `MAX_TOKEN` characters ahead, and a failed
 * search to the end of the line is not repeated. `linked`: the text is
 * the label of a link, so it holds no command button.
 */
function inline(text: string, key: string, linked = false): ReactNode[] {
  const out: ReactNode[] = [];
  const noCloser = new Map<string, number>();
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
  const link = (href: string, label: ReactNode) => (
    <a key={next()} href={href} target="_blank" rel="noopener noreferrer">
      {label}
    </a>
  );
  while (i < text.length) {
    const ch = text[i] ?? "";
    if (ch === "\\" && ESCAPABLE.includes(text[i + 1] ?? " ")) {
      plain += text[i + 1] ?? "";
      i += 2;
      continue;
    }
    if (ch === "&") {
      const entity = at(ENTITY, text, i);
      if (entity) {
        plain += ENTITIES[entity[1] ?? ""] ?? entity[0];
        i += entity[0].length;
        continue;
      }
    }
    if (ch === "`") {
      let run = 1;
      while (text[i + run] === "`") run += 1;
      const mark = "`".repeat(run);
      const end = closer(text, mark, i + run, noCloser, () => true);
      if (end > 0) {
        const code = text.slice(i + run, end);
        push(<code key={next()}>{code.trim() || code}</code>);
        i = end + run;
        continue;
      }
      plain += mark;
      i += run;
      continue;
    }
    if (ch === "[") {
      const found = at(LINK, text, i);
      if (found) {
        const label = inline(found[1] ?? "", next(), true);
        const url = found[2] ?? "";
        push(
          safeUrl(url) ? link(url, label) : <span key={next()}>{label}</span>,
        );
        i += found[0].length;
        continue;
      }
    }
    if (ch === "<") {
      const auto = at(AUTOLINK, text, i);
      if (auto?.[1] && safeUrl(auto[1])) {
        push(link(auto[1], auto[1]));
        i += auto[0].length;
        continue;
      }
    }
    if (
      (ch === "h" || ch === "H") &&
      !/\w/.test(text[i - 1] ?? "") &&
      text.slice(i, i + 4).toLowerCase() === "http"
    ) {
      const bare = at(BARE_URL, text, i);
      if (bare && safeUrl(bare[0])) {
        push(link(bare[0], bare[0]));
        i += bare[0].length;
        continue;
      }
    }
    if (ch === "/" && !linked) {
      const name = commandAt(text, i);
      if (name) {
        push(<CommandWord key={next()} name={name} />);
        i += 1 + name.length;
        continue;
      }
    }
    const emphasis = delimited(text, i, noCloser);
    if (emphasis) {
      const [kind, inner, length] = emphasis;
      const children = inline(inner, next(), linked);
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
 * The position of the first valid `mark` after `from`, within
 * `MAX_TOKEN` characters, or -1. When a search reaches the end of the
 * line, `noCloser` remembers it, so a later start of the same mark does
 * not search again.
 */
function closer(
  text: string,
  mark: string,
  from: number,
  noCloser: Map<string, number>,
  valid: (end: number) => boolean,
): number {
  const known = noCloser.get(mark);
  if (known !== undefined && from >= known) return -1;
  const limit = from + MAX_TOKEN;
  let end = text.indexOf(mark, from);
  while (end >= 0 && end <= limit) {
    if (valid(end)) return end;
    end = text.indexOf(mark, end + 1);
  }
  if (end < 0) noCloser.set(mark, Math.min(known ?? from, from));
  return -1;
}

/**
 * The emphasis that starts at `i`: its kind, its inner text and its whole
 * length, or null. An underscore inside a word (snake_case) is text.
 */
function delimited(
  text: string,
  i: number,
  noCloser: Map<string, number>,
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
    const end = closer(text, mark, start + 1, noCloser, (pos) => {
      const before = text[pos - 1] ?? "";
      const after = text[pos + mark.length] ?? "";
      const okAfter = mark[0] !== "_" || !/\w/.test(after);
      // A single mark must not be the start of a double mark.
      const single = mark.length === 1 && after === mark;
      return !/\s/.test(before) && okAfter && !single;
    });
    if (end > start) {
      return [kind, text.slice(start, end), end + mark.length - i];
    }
  }
  return null;
}
