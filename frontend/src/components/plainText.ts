/**
 * Text that nobody checked, for a place that shows plain text: the text of an
 * agent or of another system. React shows it as text in any case. These
 * functions also show the characters that hide or turn other text.
 */

// The control characters, and the characters that change the direction or
// hide text. A tab and a line end stay in a value.
const HIDDEN =
  // eslint-disable-next-line no-control-regex
  /[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u00ad\u061c\u180e\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]/g;

/** The text with each hidden character as its code, for example ⟨U+202E⟩. */
export function visible(text: string): string {
  return text.replace(
    HIDDEN,
    (c) => `⟨U+${c.charCodeAt(0).toString(16).toUpperCase().padStart(4, "0")}⟩`,
  );
}

/** One line of text, cut: a name, a title or the start of a message. */
export function nameText(text: string, max = 200): string {
  const cut = text.length > max ? `${text.slice(0, max)}…` : text;
  return visible(cut.replace(/[\t\r\n]+/g, " ")) || "(no name)";
}
