/**
 * The file types that the code browser highlights (TASK-113). This module
 * does not import the highlighter, so the main bundle stays small. The
 * highlighter (`highlighter.ts`) loads on demand.
 */

/** Above this count of characters, a file stays plain text. */
export const HIGHLIGHT_MAX_CHARS = 100_000;

/** The highlighter language of each file extension (lower case). */
const BY_EXTENSION: Record<string, string> = {
  py: "python",
  pyi: "python",
  toml: "ini",
  ini: "ini",
  cfg: "ini",
  json: "json",
  jsonl: "json",
  yaml: "yaml",
  yml: "yaml",
  md: "markdown",
  markdown: "markdown",
  sh: "bash",
  bash: "bash",
  sql: "sql",
  ts: "typescript",
  tsx: "typescript",
  mts: "typescript",
  js: "javascript",
  jsx: "javascript",
  mjs: "javascript",
  css: "css",
  html: "xml",
  xml: "xml",
  svg: "xml",
};

/** The highlighter language of each full file name. */
const BY_NAME: Record<string, string> = {
  ".bashrc": "bash",
  ".profile": "bash",
  "uv.lock": "ini",
  "poetry.lock": "ini",
};

/** The language of `path`, or null for a file type with no highlighting.
 * The browser never guesses a language from the content. */
export function languageOf(path: string): string | null {
  const name = (path.split("/").pop() ?? "").toLowerCase();
  const byName = BY_NAME[name];
  if (byName) return byName;
  const dot = name.lastIndexOf(".");
  if (dot <= 0) return null;
  return BY_EXTENSION[name.slice(dot + 1)] ?? null;
}
