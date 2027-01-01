import { closesFence, DETAILS_OPEN, FENCE, SUMMARY } from "./markdownText";

/** A line that is only the start of a block, for example "##" or "-". */
const BARE = /^\s*(?:[-*+_]{1,2}|#{1,6}|`{1,2}|~{1,2}|\d{1,9}[.)])\s*$/;
/** A link that did not end: its label, and maybe a part of its address. */
const LINK = /\[([^[\]\n]{0,300})(?:\](?:\([^()\s]*)?)?$/;
const MARKS = ["**", "__", "~~", "*", "_"];

/**
 * Markdown that somebody still writes (TASK-310): a form that shows as the finished
 * text will show. So an open "**" makes bold text at once, and no mark or address
 * shows for a moment. Only the last line can be open: no inline mark goes over a line.
 */
export function closeMarkdown(text: string): string {
  const lines = text.split("\n");
  if (openFence(lines)) return text;
  const last = lines.pop() ?? "";
  const row = /^\s*\|/;
  // The first line of a table is no table before the line below it.
  const begins = row.test(last) && !row.test(lines.at(-1) ?? "");
  if (!BARE.test(last) && !begins) lines.push(closeLine(last));
  return lines.join("\n");
}

function openFence(lines: string[]): boolean {
  let open = "";
  for (const line of lines) {
    const mark = FENCE.exec(line)?.[1];
    if (!mark) continue;
    if (!open) open = mark;
    else if (closesFence(line, open)) open = "";
  }
  return open !== "";
}

function closeLine(line: string): string {
  // Keep complete task markers and summaries intact when they arrive last.
  if (
    /^\s*[-*+][ \t]+\[[ xX]\][ \t]*$/.test(line) ||
    SUMMARY.test(line) ||
    DETAILS_OPEN.test(line)
  )
    return line;
  const open: string[] = [];
  let i = 0;
  while (i < line.length) {
    if (line[i] === "\\") {
      i += 2;
      continue;
    }
    if (line[i] === "`") {
      const run = /^`+/.exec(line.slice(i))?.[0] ?? "`";
      const end = line.indexOf(run, i + run.length);
      if (end < 0) {
        const code = line.slice(i + run.length);
        // A mark that closes the code can have arrived in part.
        const whole = code.replace(/`+$/, "");
        return whole.trim()
          ? closed(line.slice(0, i + run.length) + whole + run, open)
          : closed(line.slice(0, i), open);
      }
      i = end + run.length;
      continue;
    }
    const mark = MARKS.find((m) => line.startsWith(m, i));
    if (!mark) {
      i += 1;
      continue;
    }
    const before = line[i - 1] ?? " ";
    const after = line[i + mark.length] ?? "";
    if (open.at(-1) === mark && !/\s/.test(before)) open.pop();
    else if (!/\w/.test(before)) {
      // A mark at the end opens something that is not there yet.
      if (after === "") return closed(line.slice(0, i), open);
      if (!/\s/.test(after)) open.push(mark);
    }
    i += mark.length;
  }
  return closed(line.replace(LINK, "$1"), open);
}

/** `line` with the end of each open mark. */
function closed(line: string, open: string[]): string {
  let text = open.length > 0 ? line.trimEnd() : line;
  for (const mark of open.toReversed()) {
    // The first half of "**" can be there.
    if (mark.length === 2 && text.endsWith(mark[0] ?? ""))
      text = text.slice(0, -1);
    text += mark;
  }
  return text;
}
