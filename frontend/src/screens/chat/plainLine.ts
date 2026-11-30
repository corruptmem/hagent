/**
 * A line of Markdown as plain text for a one-line row (TASK-73): no
 * heading mark, no bold or emphasis marks, no code ticks, and the text of
 * each link.
 *
 * `__` counts as emphasis only at a word boundary and around text that is
 * not a bare identifier. An identifier such as `__init__` or
 * `light.__x__` keeps its underscores.
 */
export function plainLine(line: string | null | undefined): string {
  if (!line) return "";
  return line
    .replace(/^#{1,6}\s+/, "")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\*\*(\S(?:.*?\S)?)\*\*/g, "$1")
    .replace(
      /(^|[^\w.])__(?=[^\s_])(.+?[^\s_])__(?!\w)/g,
      (all: string, before: string, inner: string) =>
        /^[\w.]+$/.test(inner) ? all : before + inner,
    )
    .replace(/`([^`]*)`/g, "$1");
}
