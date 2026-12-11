/**
 * Text that nobody checked, for a place that shows plain text: the text of an
 * agent or of another system. React shows it as text in any case. These
 * functions also show the characters that hide or turn other text.
 */

// The characters with no visible form: control characters (a tab and a line
// end stay), the ones that change the direction, the ones that a font ignores
// (tag characters, variation selectors, fillers), the blank Braille pattern
// and half of a surrogate pair. Tag characters can hold a whole hidden text.
// U+FE0F after a symbol stays: it only selects the colour form of the symbol.
// A space of another width stays: it shows as a space.
const HIDDEN =
  /(?<!\p{Extended_Pictographic}|[0-9#*](?=\ufe0f\u20e3))\ufe0f|(?!\ufe0f)[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}\p{Default_Ignorable_Code_Point}\p{Noncharacter_Code_Point}\u2800]/gu;
const KEPT = /[\t\n]/;

/** The text with each hidden character as its code, for example ⟨U+202E⟩. */
export function visible(text: string): string {
  return text.replace(HIDDEN, (c) =>
    KEPT.test(c)
      ? c
      : `⟨U+${(c.codePointAt(0) ?? 0).toString(16).toUpperCase().padStart(4, "0")}⟩`,
  );
}

/** One line of text, cut: a name, a title or the start of a message. */
export function nameText(text: string, max = 200): string {
  // The cut must not leave half of a character.
  const start = text.slice(0, max).replace(/[\ud800-\udbff]$/, "");
  const cut = text.length > max ? `${start}…` : text;
  return visible(cut.replace(/[\t\r\n]+/g, " ")) || "(no name)";
}
