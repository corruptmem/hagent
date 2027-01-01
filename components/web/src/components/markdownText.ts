/** A line that opens or closes a Markdown code fence. */
export const FENCE = /^\s{0,3}(`{3,}|~{3,})/;

export function closesFence(line: string, mark: string): boolean {
  const close = FENCE.exec(line)?.[1];
  return close !== undefined && close.startsWith(mark) && line.trim() === close;
}

export const DETAILS_OPEN =
  /^ {0,3}<details>(?:[ \t]*<summary>(.*?)<\/summary>)?[ \t]*$/is;
const DETAILS_CLOSE = /^ {0,3}<\/details>[ \t]*$/i;
export const SUMMARY = /^ {0,3}<summary>([^\n]*?)<\/summary>[ \t]*$/i;

/** Index the pairs in one block context. A code fence contains only code. */
export function detailsPairs(lines: string[]): Map<number, number> {
  const starts: number[] = [];
  const pairs = new Map<number, number>();
  let fence = "";
  for (const [i, line] of lines.entries()) {
    if (fence) {
      if (closesFence(line, fence)) fence = "";
    } else if (DETAILS_OPEN.test(line)) {
      starts.push(i);
    } else if (DETAILS_CLOSE.test(line)) {
      const start = starts.pop();
      if (start !== undefined) pairs.set(start, i);
    } else {
      fence = FENCE.exec(line)?.[1] ?? "";
    }
  }
  return pairs;
}

/** True when `url` is a link that the chat may open. */
export function safeUrl(url: string): boolean {
  const value = url.trim();
  // A control character or a space can hide a scheme from the check.
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u001f\u007f\s]/.test(value)) return false;
  if (!/^(https?:\/\/|mailto:)/i.test(value)) return false;
  try {
    const parsed = new URL(value);
    return ["http:", "https:", "mailto:"].includes(parsed.protocol);
  } catch {
    return false;
  }
}

/**
 * Cut a long Markdown text at a line boundary for "Show more". An open
 * code fence gets its closing line, so the cut text does not change the
 * look of the rest. Returns null when the text is short enough.
 */
export function cutMarkdown(
  text: string,
  maxChars: number,
  maxLines: number,
): string | null {
  const cut = cutText(text, maxChars, maxLines);
  if (cut == null) return null;
  const fences = cut.split("\n").filter((l) => FENCE.test(l)).length;
  return fences % 2 === 1 ? `${cut}\n\`\`\`` : cut;
}

/**
 * Cut a long text at a line boundary, or at `maxChars` when one line is
 * longer. Returns null when the text is short enough.
 */
export function cutText(
  text: string,
  maxChars: number,
  maxLines: number,
): string | null {
  const lines = text.split("\n");
  if (text.length <= maxChars && lines.length <= maxLines) return null;
  let cut = lines.slice(0, maxLines).join("\n");
  if (cut.length > maxChars) {
    const end = cut.lastIndexOf("\n", maxChars);
    cut = end > maxChars / 2 ? cut.slice(0, end) : cut.slice(0, maxChars);
  }
  return cut.trimEnd();
}
