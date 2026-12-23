/** The pure helpers of the MCP Apps view (TASK-210.5). */

/** The HTML of a `resources/read` result, or null. */
export function viewHtml(result: unknown): string | null {
  const contents = (result as { contents?: unknown } | null)?.contents;
  if (!Array.isArray(contents)) return null;
  for (const item of contents as Record<string, unknown>[]) {
    if (typeof item.text === "string") return item.text;
    if (typeof item.blob === "string") {
      try {
        return new TextDecoder().decode(
          Uint8Array.from(atob(item.blob), (c) => c.charCodeAt(0)),
        );
      } catch {
        return null;
      }
    }
  }
  return null;
}
