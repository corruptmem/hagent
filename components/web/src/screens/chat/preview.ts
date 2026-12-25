/** The text without the marks of Markdown that a line of text shows most. */
export function plain(text: string): string {
  return text
    .replace(/^#{1,6} /, "")
    .replace(/\*\*|`/g, "")
    .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1");
}
