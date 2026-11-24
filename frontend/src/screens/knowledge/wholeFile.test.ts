import { describe, expect, it } from "vitest";
import type { ItemContent } from "../../api/types";
import { NOTES } from "../../help";
import {
  MAX_WHOLE_CHARS,
  MAX_WHOLE_PARTS,
  WholeFileError,
  charCount,
  loadWholeFile,
  saveBodyBytes,
  withLf,
} from "./wholeFile";
import { ApiError } from "../../api/client";

const NOW = "2026-11-24T12:00:00+00:00";

function part(
  text: string,
  number: number,
  parts: number,
  change: Partial<ItemContent> = {},
): ItemContent {
  return {
    path: "notes.md",
    kind: "file",
    version: 7,
    size: 0,
    updated_at: NOW,
    updated_by_agent_id: null,
    content: text,
    part: number,
    parts,
    ...change,
  };
}

/** A fake read of the parts of `texts`, as the app splits them. */
function reader(
  texts: string[],
  change: (n: number) => Partial<ItemContent> = () => ({}),
) {
  const size = new TextEncoder().encode(texts.join("")).length;
  const sections: string[] = [];
  const read = (_store: string, _path: string, section: string) => {
    sections.push(section);
    const n = Number(section.slice(5));
    return Promise.resolve(
      part(texts[n - 1] ?? "", n, texts.length, { size, ...change(n) }),
    );
  };
  return { read, sections };
}

describe("loadWholeFile", () => {
  it("joins the parts in order", async () => {
    const { read, sections } = reader(["ab", "cd", "e"]);
    await expect(loadWholeFile("s", "notes.md", 3, read)).resolves.toEqual({
      text: "abcde",
      version: 7,
    });
    expect(sections).toEqual(["part 1", "part 2", "part 3"]);
  });

  it("counts characters as code points, as the app splits", async () => {
    // Two code points per part; the emoji is two UTF-16 units.
    const { read } = reader(["a\u{1F600}", "éb", "c"]);
    const whole = await loadWholeFile("s", "notes.md", 3, read);
    expect(whole.text).toBe("a\u{1F600}ébc");
    expect(charCount(whole.text)).toBe(5);
  });

  it("stops at a version change and reads no more parts", async () => {
    const { read, sections } = reader(["ab", "cd", "e"], (n) =>
      n === 2 ? { version: 8 } : {},
    );
    await expect(loadWholeFile("s", "notes.md", 3, read)).rejects.toThrow(
      "part 1 had version 7, part 2 had version 8",
    );
    expect(sections).toEqual(["part 1", "part 2"]);
  });

  it("names one part in the singular", async () => {
    const { read } = reader(["ab", "cd", "e"], (n) =>
      n === 2 ? { parts: 1 } : {},
    );
    await expect(loadWholeFile("s", "notes.md", 3, read)).rejects.toThrow(
      "The file now has 1 part, not 3 parts.",
    );
  });

  it("reports a missing later part as a change during the load", async () => {
    const { read } = reader(["ab", "cd", "e"]);
    const failing = (s: string, p: string, section: string) =>
      section === "part 3"
        ? Promise.reject(new ApiError(404, "not_found", "no part 3"))
        : read(s, p, section);
    await expect(loadWholeFile("s", "notes.md", 3, failing)).rejects.toThrow(
      "The file changed while the editor loaded its parts: part 3 is not there now.",
    );
  });

  it("stops when the part count changes", async () => {
    const { read } = reader(["ab", "cd", "e"], (n) =>
      n === 3 ? { parts: 4 } : {},
    );
    await expect(loadWholeFile("s", "notes.md", 3, read)).rejects.toThrow(
      "The file now has 4 parts, not 3 parts.",
    );
  });

  it("stops when a part is short or the size does not match", async () => {
    const short = reader(["ab", "c", "d"]);
    await expect(
      loadWholeFile("s", "notes.md", 3, short.read),
    ).rejects.toBeInstanceOf(WholeFileError);
    const size = reader(["ab", "cd", "e"], () => ({ size: 6 }));
    await expect(loadWholeFile("s", "notes.md", 3, size.read)).rejects.toThrow(
      "they have 5 bytes, the file has 6 bytes",
    );
  });

  it("stops when the item is not a file", async () => {
    const { read } = reader(["ab", "c"], () => ({ kind: "document" }));
    await expect(loadWholeFile("s", "notes.md", 2, read)).rejects.toThrow(
      "not a file",
    );
  });

  it("reads nothing above the part limit", async () => {
    const { read, sections } = reader(["a"]);
    await expect(
      loadWholeFile("s", "notes.md", MAX_WHOLE_PARTS + 1, read),
    ).rejects.toThrow("at most 10 parts (200,000 characters)");
    expect(sections).toEqual([]);
  });

  it("names the limit of the code in the help text", () => {
    // 20,000 characters for each part (READ_PART_CHARS of the app).
    expect(MAX_WHOLE_CHARS).toBe(MAX_WHOLE_PARTS * 20_000);
    const limit = `${String(MAX_WHOLE_PARTS)} parts (${MAX_WHOLE_CHARS.toLocaleString("en")} characters)`;
    expect(NOTES.storeWholeTooLarge("11")).toContain(limit);
    expect(NOTES.storeDraftTooLarge("1")).toContain(
      MAX_WHOLE_CHARS.toLocaleString("en"),
    );
  });

  it("compares line ends as LF and counts the JSON bytes of a save", () => {
    expect(withLf("a\r\nb\rc\n")).toBe("a\nb\nc\n");
    // {"content":"é","base_version":3}: é is 2 bytes in UTF-8.
    expect(saveBodyBytes("\u00e9", 3)).toBe(33);
    // A control character is \u0001 in JSON: 6 bytes.
    expect(saveBodyBytes("\u0001", 3)).toBe(37);
  });
});
