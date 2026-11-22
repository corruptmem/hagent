// Path helpers of the shared file explorer (task-45, task-49). A path is
// relative and uses "/" between parts. "" is the top folder.

/** The folder that holds a path. The parent of a top entry is "". */
export function parentOf(path: string): string {
  const cut = path.lastIndexOf("/");
  return cut < 0 ? "" : path.slice(0, cut);
}

/** The last part of a path. */
export function baseName(path: string): string {
  return path.slice(path.lastIndexOf("/") + 1);
}

/** Each folder from the top down to the path itself, without "". */
export function ancestors(path: string): string[] {
  if (!path) return [];
  const parts = path.split("/");
  return parts.map((_, index) => parts.slice(0, index + 1).join("/"));
}

/** True when `path` is `folder` or inside it. */
export function isInside(path: string, folder: string): boolean {
  return path === folder || path.startsWith(`${folder}/`);
}

const LONG_DATE: Intl.DateTimeFormatOptions = {
  weekday: "short",
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
};

/** A time as readable local text, for example "Sun, 22 Nov 2026, 14:03". */
export function readableTime(value: string): string {
  return new Date(value).toLocaleString(undefined, LONG_DATE);
}

/** The local day of a time, for example "2026-11-22". */
export function dayKey(value: string): string {
  const date = new Date(value);
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}

/** The name of a day group: "Today", "Yesterday" or the date. */
export function dayLabel(value: string, now: Date = new Date()): string {
  const key = dayKey(value);
  if (key === dayKey(now.toISOString())) return "Today";
  const yesterday = new Date(now);
  yesterday.setDate(now.getDate() - 1);
  if (key === dayKey(yesterday.toISOString())) return "Yesterday";
  return new Date(value).toLocaleDateString(undefined, {
    weekday: "long",
    day: "numeric",
    month: "long",
    year: "numeric",
  });
}

export type PreviewKind = "markdown" | "json" | "csv" | "text";

/** How the preview formats a text file: from its name and content type. */
export function previewKind(path: string, contentType: string): PreviewKind {
  const name = path.toLowerCase();
  if (name.endsWith(".md") || name.endsWith(".markdown")) return "markdown";
  if (contentType === "text/markdown") return "markdown";
  if (name.endsWith(".json") || contentType === "application/json")
    return "json";
  if (name.endsWith(".csv") || contentType === "text/csv") return "csv";
  return "text";
}
