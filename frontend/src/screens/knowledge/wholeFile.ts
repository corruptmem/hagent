import { ApiError, api } from "../../api/client";
import type { ItemContent } from "../../api/types";
import { NOTES } from "../../help";

/**
 * Whole-file editing of a file that arrives in parts (task-54).
 *
 * The read route sends a file of more than 20,000 characters in parts. A
 * save sends the whole text, so the editor must never open on one part.
 * The UI joins the parts on the client instead of a new server route:
 *
 * - Each part response names the version of the item. A version grows on
 *   each change, so parts with one version come from one text.
 * - The join checks the part numbers, the part count, the part lengths and
 *   the UTF-8 size of the item. A failed check opens no editor.
 * - The save sends `base_version`. The server refuses a save over a newer
 *   version with `version_conflict`, so a late change is never lost.
 *
 * This keeps the API without a second read path that skips the part rule.
 */

/** The most parts that the editor loads: 10 parts of 20,000 characters. */
export const MAX_WHOLE_PARTS = 10;

/** The most characters of a whole-file edit, also for the draft. */
export const MAX_WHOLE_CHARS = 200_000;

/**
 * The most bytes of the JSON body of a save. The app refuses a body above
 * 1 MiB (1,048,576 bytes, the aiohttp default `client_max_size`). The
 * margin keeps room for headers of a proxy and for rounding.
 */
export const MAX_SAVE_BYTES = 1_000_000;

/** The whole text of a file and the version that all its parts had. */
export interface WholeFile {
  text: string;
  version: number;
}

/** A load that stopped. `message` tells the user what happened. */
export class WholeFileError extends Error {
  override name = "WholeFileError";
}

/** The number of characters (Unicode code points, as the app counts). */
export function charCount(text: string): number {
  // A surrogate pair is two UTF-16 units but one code point.
  const pairs = text.match(/[\uD800-\uDBFF][\uDC00-\uDFFF]/g);
  return text.length - (pairs?.length ?? 0);
}

function utf8Size(text: string): number {
  return new TextEncoder().encode(text).length;
}

/** The UTF-8 bytes of the JSON body that a save of `content` sends. */
export function saveBodyBytes(content: string, baseVersion: number): number {
  return utf8Size(JSON.stringify({ content, base_version: baseVersion }));
}

/**
 * The text with each CRLF and CR line end as LF. A textarea gives LF line
 * ends only, so a draft and its loaded text compare in this form.
 */
export function withLf(text: string): string {
  return text.replace(/\r\n?/g, "\n");
}

function partsText(n: number): string {
  return n === 1 ? "1 part" : `${String(n)} parts`;
}

async function readPart(
  read: (
    storeId: string,
    path: string,
    section: string,
  ) => Promise<ItemContent>,
  storeId: string,
  path: string,
  number: number,
): Promise<ItemContent> {
  try {
    return await read(storeId, path, `part ${String(number)}`);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404)
      throw new WholeFileError(
        number === 1
          ? "The file is not there now. The editor did not open. Load the current version."
          : `The file changed while the editor loaded its parts: part ${String(number)} is not there now. The editor did not open. Load the current version and try again.`,
      );
    throw error;
  }
}

/** True when the editor can load a file of `parts` parts. */
export function wholeFileFits(parts: number): boolean {
  return parts <= MAX_WHOLE_PARTS;
}

/**
 * Read every part of a file from the server and join them. Each read goes
 * to the server, never to the query cache: cached parts could agree on an
 * old version. Throws `WholeFileError` when the join is not exact.
 */
export async function loadWholeFile(
  storeId: string,
  path: string,
  parts: number,
  read: (
    storeId: string,
    path: string,
    section: string,
  ) => Promise<ItemContent> = api.readItem,
): Promise<WholeFile> {
  if (!wholeFileFits(parts))
    throw new WholeFileError(NOTES.storeWholeTooLarge(String(parts)));
  const texts: string[] = [];
  let first: ItemContent | null = null;
  for (let number = 1; number <= parts; number += 1) {
    const part = await readPart(read, storeId, path, number);
    first ??= part;
    if (part.kind !== "file")
      throw new WholeFileError(
        "The item is not a file now, so the editor cannot open it.",
      );
    if (part.version !== first.version)
      throw new WholeFileError(
        `The file changed while the editor loaded its parts: part 1 had version ${String(first.version)}, part ${String(number)} had version ${String(part.version)}. The editor did not open. Try again.`,
      );
    if (part.parts !== parts || part.part !== number)
      throw new WholeFileError(
        `The file now has ${partsText(part.parts ?? 1)}, not ${partsText(parts)}. The editor did not open. Load the current version and try again.`,
      );
    texts.push(part.content);
  }
  if (!first) throw new WholeFileError("The file has no parts.");
  // Each part except the last has the same length; the last is not empty.
  const size = charCount(texts[0] ?? "");
  const lengths = texts.map(charCount);
  const exact =
    lengths.slice(0, -1).every((n) => n === size) &&
    (lengths.at(-1) ?? 0) > 0 &&
    (lengths.at(-1) ?? 0) <= size;
  const text = texts.join("");
  if (!exact || utf8Size(text) !== first.size)
    throw new WholeFileError(
      `The parts do not join to the whole file: they have ${String(utf8Size(text))} bytes, the file has ${String(first.size)} bytes. The editor did not open. Try again.`,
    );
  if (charCount(text) > MAX_WHOLE_CHARS)
    throw new WholeFileError(NOTES.storeWholeTooLarge(String(parts)));
  return { text, version: first.version };
}
