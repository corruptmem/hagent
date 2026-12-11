import { describe, expect, it } from "vitest";
import { nameText, visible } from "./plainText";

const char = (code: number) => String.fromCodePoint(code);

describe("visible", () => {
  it.each([
    0x0, 0xad, 0x34f, 0x115f, 0x1160, 0x17b4, 0x200b, 0x200d, 0x202e, 0x2028,
    0x2060, 0x2800, 0x3164, 0xfe00, 0xfe0f, 0xfeff, 0xffa0, 0xffff, 0xe0001,
    0xe0041, 0xe007f, 0xe0100,
  ])("shows the code of a character with no visible form: %s", (code) => {
    const hex = code.toString(16).toUpperCase().padStart(4, "0");
    expect(visible(`a${char(code)}b`)).toBe(`a⟨U+${hex}⟩b`);
  });

  it("shows a whole hidden text of tag characters", () => {
    const hidden = [0xe0067, 0xe006f].map(char);
    expect(visible(`Hi${hidden.join("")}`)).toBe("Hi⟨U+E0067⟩⟨U+E006F⟩");
  });

  it("shows half of a surrogate pair", () => {
    expect(visible("a\ud800b")).toBe("a⟨U+D800⟩b");
  });

  it("keeps the text that a person can see", () => {
    const warning = `${char(0x26a0)}${char(0xfe0f)}`;
    const key = `1${char(0xfe0f)}${char(0x20e3)}`;
    const text = `Tab\tline\nÜber 3${char(0xa0)}km 漢字 ${warning} ${key} 🎉`;
    expect(visible(text)).toBe(text);
    // Only one selector belongs to a symbol.
    expect(visible(`${warning}${char(0xfe0f)}`)).toBe(`${warning}⟨U+FE0F⟩`);
  });
});

describe("nameText", () => {
  it("does not cut a character in two", () => {
    expect(nameText("ab🎉cd", 3)).toBe("ab…");
    expect(nameText("ab🎉cd", 4)).toBe("ab🎉…");
  });
});
