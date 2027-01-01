import {
  Component,
  isValidElement,
  use,
  useMemo,
  useState,
  type ReactElement,
  type ReactNode,
} from "react";
import {
  closesFence,
  DETAILS_CLOSE,
  DETAILS_OPEN,
  FENCE,
  safeUrl,
  SUMMARY,
} from "./markdownText";
import { MarkdownCode } from "./MarkdownCode";
import { COMMAND_WORD, MarkdownCommands } from "./markdownCommands";
import { MathTeX } from "./math/MathTeX";
import { MAX_TEX } from "./math/limits";

/**
 * The safe Markdown renderer of the UI (task-44): agent replies in the
 * chat and the Markdown preview of the workspace.
 *
 * It turns a subset of Markdown into React elements: paragraphs, line
 * breaks, headings, lists, block quotes, code blocks, tables, rules,
 * emphasis, inline code, links and TeX maths. It writes no HTML from the
 * text: React escapes each text. Only literal details and summary
 * markers make native foldouts. A
 * link opens only an `http:`, `https:` or `mailto:` address. Any other
 * link shows its text only.
 *
 * Maths (TASK-250) is the one exception. `MathTeX` inserts the HTML that
 * KaTeX makes from the TeX source. That is safe because KaTeX builds the
 * HTML itself and escapes the text of the TeX, and `renderTex` sets
 * `trust: false`: no `\href`, no `\url`, no image and no `\html…`
 * command, so the TeX cannot add a link, a tag or an attribute. Inline
 * maths is `$…$`, `$$…$$` or `\(…\)` on one line. Block maths is `$$…$$` or
 * `\[…\]` and can span lines. An inline `$` opens only before a non-space
 * and closes only after a non-space and not before a digit, so a price
 * such as "$5 and $10" stays text. `\$` is a dollar sign. Code spans and
 * code blocks hold no maths, and emphasis never ends inside maths.
 *
 * The input can come from a model or from sandbox code, so each step has
 * a bound: each inline token has a length limit and stays on one line,
 * a TeX expression longer than `MAX_TEX` and each expression after the
 * first `MAX_MATHS` show as their source,
 * block quotes, lists and foldouts share `MAX_DEPTH`, and a text
 * longer than `MAX_MARKDOWN` shows as plain text. A table that exceeds
 * the remaining cell budget shows as plain text. The parse runs once
 * for each text. A render error shows the text as plain text.
 */
export function Markdown({
  text,
  className,
  streaming = false,
}: {
  text: string;
  /** An extra class name on the root element. */
  className?: string;
  streaming?: boolean;
}) {
  const root = className ? `markdown ${className}` : "markdown";
  return (
    <MarkdownBoundary text={text} className={root}>
      <Rendered text={text} className={root} streaming={streaming} />
    </MarkdownBoundary>
  );
}

function Rendered({
  text,
  className,
  streaming,
}: {
  text: string;
  className: string;
  streaming: boolean;
}) {
  const content = useMemo(
    () =>
      text.length > MAX_MARKDOWN ? (
        <PlainText text={text} />
      ) : (
        parse(text, streaming)
      ),
    [text, streaming],
  );
  return <div className={className}>{content}</div>;
}

/**
 * The number of expressions that the current parse can still typeset.
 * `parse` sets it, and `mathNode` counts it down. The parse is synchronous,
 * so one module value is enough.
 */
let mathsLeft = 0;

function parse(text: string, streaming: boolean): ReactNode[] {
  mathsLeft = MAX_MATHS;
  return blocks(splitLines(text), "b", 0, {
    cellsLeft: MAX_TABLE_CELLS,
    codesLeft: MAX_CODE_BLOCKS,
    streaming,
  });
}

function Foldout({
  streaming,
  title,
  children,
}: {
  streaming: boolean;
  title: ReactNode;
  children: ReactNode;
}) {
  // Keep the initial open prop constant so later renders leave native toggles alone.
  const [initiallyOpen] = useState(streaming);
  return (
    <details className="md-details" open={initiallyOpen}>
      <summary>{title}</summary>
      {children}
    </details>
  );
}

/**
 * One TeX expression. After `MAX_MATHS` expressions in one text, each
 * further expression shows its source: KaTeX work for each text stays
 * bounded.
 */
function mathNode(
  key: string,
  tex: string,
  source: string,
  display: boolean,
): ReactNode {
  if (mathsLeft <= 0) {
    return (
      <code
        key={key}
        className={display ? "md-math-source md-display" : "md-math-source"}
      >
        {source}
      </code>
    );
  }
  mathsLeft -= 1;
  return <MathTeX key={key} tex={tex} source={source} display={display} />;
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

/** The deepest nesting of block quotes, lists and foldouts. */
export const MAX_DEPTH = 10;
/** A longer text (64 KiB) shows as plain text. */
export const MAX_MARKDOWN = 64 * 1024;
/** The most TeX expressions that one text typesets (TASK-250). */
export const MAX_MATHS = 200;
/** The most HTML table cells one text renders, including padding. */
const MAX_TABLE_CELLS = 4096;
/** Beyond this many code boxes, the rest of the block shows as source. */
export const MAX_CODE_BLOCKS = 64;
/** The longest inline token (emphasis, code span, link label). */
const MAX_TOKEN = 500;

const QUOTE = /^ {0,3}>[ \t]?/;
// splitLines splits at CR and LF. Match other line separators in the
// content so that long runs of spaces do not make the patterns backtrack.
const HEADING = /^ {0,3}(#{1,6})(?:[ \t]+(.*))?$/s;
const ITEM = /^([ \t]*)([-*+]|\d{1,9}[.)])[ \t]+(.*)$/s;
const TASK = /^\[([ xX])\](?:[ \t]+|$)/;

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
    DETAILS_OPEN.test(line) ||
    DETAILS_CLOSE.test(line) ||
    mathBlock(lines, i) !== null ||
    HEADING.test(line) ||
    isRule(line) ||
    QUOTE.test(line) ||
    ITEM.test(line) ||
    isTableStart(lines, i)
  );
}

/** The delimiters of block maths: the opener and the closer. */
const MATH_BLOCKS = [
  ["$$", "$$"],
  ["\\[", "\\]"],
] as const;

/**
 * For each array of lines and each closer, the first line index of a
 * block maths search that found no closer. A later search that starts
 * before that index fails too, because no line in between ends with the
 * closer. So the searches of one array read each line at most once.
 */
const noMathClose = new WeakMap<string[], Map<string, number>>();

/**
 * The block maths that starts at line `i`: its TeX and the index of the
 * line after it, or null. The opener starts the line and the closer ends
 * the same line or a later line. A blank line or the end of the text
 * before the closer means no block, so a cut reply does not hide the
 * rest of the text.
 */
function mathBlock(lines: string[], i: number): [string, number] | null {
  const line = lines[i] ?? "";
  if (leading(line) > 3) return null;
  const first = line.trim();
  const pair = MATH_BLOCKS.find(([open]) => first.startsWith(open));
  if (!pair) return null;
  const [open, close] = pair;
  const rest = first.slice(open.length);
  if (rest.length >= close.length && rest.endsWith(close)) {
    const tex = rest.slice(0, -close.length);
    // "$$a$$ and $$b$$" is a paragraph with two inline expressions.
    if (tex.trim() === "" || tex.includes(close)) return null;
    return [tex.trim(), i + 1];
  }
  if (rest.includes(close)) return null;
  let failed = noMathClose.get(lines);
  const known = failed?.get(close);
  if (known !== undefined && i < known) return null;
  const body = [rest];
  let j = i + 1;
  for (; j < lines.length; j += 1) {
    const l = lines[j] ?? "";
    if (isBlank(l)) break;
    const t = l.trim();
    if (t.endsWith(close)) {
      body.push(t.slice(0, -close.length));
      const tex = body.join("\n").trim();
      return tex === "" ? null : [tex, j + 1];
    }
    body.push(t);
  }
  if (!failed) {
    failed = new Map();
    noMathClose.set(lines, failed);
  }
  failed.set(close, Math.max(known ?? 0, j));
  return null;
}

interface BlockContext {
  cellsLeft: number;
  codesLeft: number;
  streaming: boolean;
}

function fenceEnd(lines: string[], start: number, mark: string): number {
  let i = start + 1;
  while (i < lines.length && !closesFence(lines[i] ?? "", mark)) i += 1;
  return i;
}

function partialTag(line: string, tag: string): boolean {
  const trimmed = line.trim();
  return (
    trimmed.length >= 2 &&
    leading(line) <= 3 &&
    tag.startsWith(trimmed.toLowerCase())
  );
}

function summaryText(line: string, streaming: boolean): string | undefined {
  const summary = SUMMARY.exec(line);
  if (summary) return summary[1] ?? "";
  if (!streaming) return;
  if (partialTag(line, "<summary>")) return "";
  const title = /^ {0,3}<summary>(.*)$/is.exec(line)?.[1];
  if (title === undefined) return;
  const tail = title.lastIndexOf("<");
  return tail >= 0 && partialTag(title.slice(tail), "</summary>")
    ? title.slice(0, tail)
    : title;
}

/** Pair markers at this level. The parser handles markers in each list item itself. */
function detailsPairs(
  lines: string[],
  streaming: boolean,
): Map<number, number> {
  const starts: number[] = [];
  const pairs = new Map<number, number>();
  let i = 0;
  while (i < lines.length) {
    const line = lines[i] ?? "";
    const mark = FENCE.exec(line)?.[1];
    const maths = mathBlock(lines, i);
    if (mark) {
      i = fenceEnd(lines, i, mark) + 1;
      continue;
    }
    if (maths) {
      i = maths[1];
      continue;
    }
    if (ITEM.test(line)) {
      i = readList(lines, i).next;
      continue;
    }
    if (DETAILS_OPEN.test(line)) {
      starts.push(i);
    } else if (
      DETAILS_CLOSE.test(line) ||
      (streaming && i === lines.length - 1 && partialTag(line, "</details>"))
    ) {
      const start = starts.pop();
      if (start !== undefined) pairs.set(start, i);
    }
    i += 1;
  }
  return pairs;
}

function blocks(
  lines: string[],
  prefix: string,
  depth: number,
  context: BlockContext,
): ReactNode[] {
  const out: ReactNode[] = [];
  let details: Map<number, number> | undefined;
  let i = 0;
  while (i < lines.length) {
    const line = lines[i] ?? "";
    const key = `${prefix}${String(out.length)}`;
    if (isBlank(line)) {
      i += 1;
      continue;
    }
    const maths = mathBlock(lines, i);
    if (maths) {
      const [tex, end] = maths;
      out.push(
        <div key={key} className="md-math-block">
          {mathNode("m", tex, lines.slice(i, end).join("\n"), true)}
        </div>,
      );
      i = end;
      continue;
    }
    const fence = FENCE.exec(line);
    if (fence) {
      if (context.codesLeft === 0) {
        out.push(<PlainText key={key} text={lines.slice(i).join("\n")} />);
        break;
      }
      context.codesLeft -= 1;
      const mark = fence[1] ?? "```";
      const lang = line.slice(line.indexOf(mark) + mark.length).trim();
      const end = fenceEnd(lines, i, mark);
      const closed = end < lines.length;
      out.push(
        <MarkdownCode
          key={key}
          text={lines.slice(i + 1, end).join("\n")}
          lang={lang}
          closed={closed}
        />,
      );
      i = end + 1;
      continue;
    }
    const foldout = DETAILS_OPEN.exec(line);
    if (foldout) {
      details ??= detailsPairs(lines, context.streaming);
      const end =
        details.get(i) ?? (context.streaming ? lines.length : undefined);
      if (end !== undefined) {
        if (depth + 1 >= MAX_DEPTH) {
          out.push(
            <PlainText key={key} text={lines.slice(i, end + 1).join("\n")} />,
          );
        } else {
          let from = i + 1;
          while (from < end && isBlank(lines[from] ?? "")) from += 1;
          const summary =
            foldout[1] === undefined
              ? summaryText(
                  lines[from] ?? "",
                  context.streaming && from === end - 1,
                )
              : undefined;
          if (summary !== undefined) from += 1;
          const title = (foldout[1] ?? summary)?.trim() || "Details";
          out.push(
            <Foldout
              key={key}
              streaming={context.streaming}
              title={inline(title, `${key}s`, true)}
            >
              {blocks(lines.slice(from, end), `${key}d`, depth + 1, context)}
            </Foldout>,
          );
        }
        i = end + 1;
        continue;
      }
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
            blocks(body, `${key}q`, depth + 1, context)
          ) : (
            <PlainText text={body.join("\n")} />
          )}
        </blockquote>,
      );
      continue;
    }
    if (ITEM.test(line)) {
      const [node, next] = list(lines, i, key, depth, context);
      out.push(node);
      i = next;
      continue;
    }
    if (isTableStart(lines, i)) {
      const [node, next] = table(lines, i, key, context);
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

/** The lines of a paragraph, with a line break (or a space) between. */
function withBreaks(lines: string[], key: string): ReactNode[] {
  const out: ReactNode[] = [];
  lines.forEach((l, n) => {
    if (n > 0) out.push(<br key={`${key}br${String(n)}`} />);
    out.push(...inline(l, `${key}l${String(n)}`));
  });
  return out;
}

function readList(lines: string[], start: number) {
  const first = ITEM.exec(lines[start] ?? "");
  const indent = (first?.[1] ?? "").length;
  const ordered = /\d/.test(first?.[2] ?? "");
  const startAt = ordered ? Number.parseInt(first?.[2] ?? "1", 10) : 1;
  const items: string[][] = [];
  let loose = false;
  let contentIndent = indent;
  let i = start;
  while (i < lines.length) {
    const line = lines[i] ?? "";
    const item = ITEM.exec(line);
    if (
      item &&
      (item[1] ?? "").length === indent &&
      /\d/.test(item[2] ?? "") === ordered
    ) {
      const text = item[3] ?? "";
      items.push([text]);
      contentIndent = line.length - text.length;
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
      current.push(line.slice(Math.min(leading(line), contentIndent)));
      i += 1;
      continue;
    }
    if (startsBlock(lines, i)) break;
    // A lazy continuation line of the item text.
    current.push(line.trim());
    i += 1;
  }
  return { items, loose, ordered, startAt, next: i };
}

function list(
  lines: string[],
  start: number,
  key: string,
  depth: number,
  context: BlockContext,
): [ReactNode, number] {
  const { items, loose, ordered, startAt, next } = readList(lines, start);
  const children = items.map((body, n) => {
    const itemKey = `${key}i${String(n)}`;
    const task =
      ordered || depth + 1 >= MAX_DEPTH ? null : TASK.exec(body[0] ?? "");
    if (task) body[0] = (body[0] ?? "").slice(task[0].length);
    const content =
      depth + 1 < MAX_DEPTH
        ? blocks(body, itemKey, depth + 1, context)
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
    return (
      <li key={itemKey} className={task ? "md-task" : undefined}>
        {task && (
          <input
            type="checkbox"
            checked={task[1] !== " "}
            disabled
            aria-label="Task"
          />
        )}
        {shown}
      </li>
    );
  });
  const node = ordered ? (
    <ol key={key} start={startAt === 1 ? undefined : startAt}>
      {children}
    </ol>
  ) : (
    <ul key={key}>{children}</ul>
  );
  return [node, next];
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
  budget: BlockContext,
): [ReactNode, number] {
  let i = start + 2;
  while (i < lines.length && (lines[i] ?? "").includes("|")) i += 1;

  const head = cells(lines[start] ?? "");
  // Each body row gets as many cells as the header, even when it is short.
  const cellCount = head.length * (i - start - 1);
  if (cellCount > budget.cellsLeft) {
    return [<PlainText key={key} text={lines.slice(start, i).join("\n")} />, i];
  }
  budget.cellsLeft -= cellCount;

  const align = cells(lines[start + 1] ?? "").map((c) =>
    c.startsWith(":") && c.endsWith(":")
      ? "center"
      : c.endsWith(":")
        ? "right"
        : undefined,
  );
  const rows = lines.slice(start + 2, i).map(cells);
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

const ESCAPABLE = "\\`*_{}[]()#+-.!|~<>$";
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
  const maths = mathSpans(text);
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
    const span = maths?.starts.get(i);
    if (span) {
      push(mathNode(next(), span.tex, text.slice(i, span.end), span.display));
      i = span.end;
      continue;
    }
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
    const emphasis = delimited(text, i, noCloser, maths);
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
  maths: MathSpans | null,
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
      return !/\s/.test(before) && okAfter && !single && !inMath(maths, pos);
    });
    if (end > start) {
      return [kind, text.slice(start, end), end + mark.length - i];
    }
  }
  return null;
}

interface MathSpan {
  /** The index after the closer. */
  end: number;
  tex: string;
  display: boolean;
}

interface MathSpans {
  /** Each span by the index of its opener. */
  starts: Map<number, MathSpan>;
  /** The opener indexes, in order. */
  order: number[];
}

/**
 * The inline maths of one line or cell (TASK-250), or null when the line
 * has none. It scans the line once, in the order of `inline`: an escape
 * and a code span come first, so they hold no maths. `$$…$$` is display
 * maths. `$…$` follows the pandoc rule: the opener is not before a space,
 * and the closer is not after a space and not before a digit. The next
 * unescaped `$` after the opener is the closer, or the opener is text.
 * `\(…\)` is inline maths too.
 */
function mathSpans(text: string): MathSpans | null {
  if (!text.includes("$") && !text.includes("\\(")) return null;
  const starts = new Map<number, MathSpan>();
  const order: number[] = [];
  const noCloser = new Map<string, number>();
  const found = new Map<string, [number, number]>();
  const add = (start: number, open: number, end: number, close: number) => {
    starts.set(start, {
      end: end + close,
      tex: text.slice(start + open, end),
      display: text.startsWith("$$", start),
    });
    order.push(start);
    return end + close;
  };
  let i = 0;
  while (i < text.length) {
    const ch = text[i] ?? "";
    if (ch === "\\") {
      if (text[i + 1] === "(") {
        const end = mathCloser(text, "\\)", i + 2, found, () => true);
        if (end > i + 2) {
          i = add(i, 2, end, 2);
          continue;
        }
      }
      i += ESCAPABLE.includes(text[i + 1] ?? " ") ? 2 : 1;
      continue;
    }
    if (ch === "`") {
      let run = 1;
      while (text[i + run] === "`") run += 1;
      const end = closer(text, "`".repeat(run), i + run, noCloser, () => true);
      i = end > 0 ? end + run : i + run;
      continue;
    }
    if (ch === "$" && text[i + 1] === "$") {
      const end = mathCloser(text, "$$", i + 2, found, () => true);
      if (end > i + 2 && text.slice(i + 2, end).trim()) {
        i = add(i, 2, end, 2);
        continue;
      }
      i += 2;
      continue;
    }
    if (ch === "$" && !/\s/.test(text[i + 1] ?? " ")) {
      // The next unescaped "$" decides: when it cannot close, the opener
      // is text. So in "$5. Then $x$" only "$x$" is maths.
      const end = mathCloser(
        text,
        "$",
        i + 2,
        found,
        (pos) => text[pos - 1] !== "\\",
      );
      if (
        end > 0 &&
        !/\s/.test(text[end - 1] ?? "") &&
        !/\d/.test(text[end + 1] ?? "")
      ) {
        i = add(i, 1, end, 1);
        continue;
      }
    }
    i += 1;
  }
  return order.length > 0 ? { starts, order } : null;
}

/**
 * The position of the first valid `mark` at or after `from`, or -1 when
 * it is not within `MAX_TEX` characters. The validity of a closer does
 * not depend on its opener, so `found` keeps the last search for each
 * mark: a later search that starts before the closer it found gets the
 * same closer without a new scan.
 */
function mathCloser(
  text: string,
  mark: string,
  from: number,
  found: Map<string, [number, number]>,
  valid: (end: number) => boolean,
): number {
  const last = found.get(mark);
  let end: number;
  if (last && from >= last[0] && (last[1] < 0 || from <= last[1])) {
    end = last[1];
  } else {
    end = text.indexOf(mark, from);
    while (end >= 0 && !valid(end)) end = text.indexOf(mark, end + 1);
    found.set(mark, [from, end]);
  }
  return end >= 0 && end - from <= MAX_TEX ? end : -1;
}

/** True when `pos` is inside an inline maths span of the line. */
function inMath(maths: MathSpans | null, pos: number): boolean {
  if (!maths) return false;
  // The last opener before `pos`, by binary search.
  let lo = 0;
  let hi = maths.order.length - 1;
  let start = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const at = maths.order[mid] ?? 0;
    if (at < pos) {
      start = at;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  const span = maths.starts.get(start);
  return span !== undefined && pos < span.end;
}
