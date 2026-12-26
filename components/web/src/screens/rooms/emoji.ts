import { nameText } from "../../components/plainText";

/** The emojis of the picker. Each other one goes into its text field. */
export const COMMON_EMOJIS = [
  "👍",
  "👎",
  "❤️",
  "😂",
  "🎉",
  "👀",
  "✅",
  "❓",
] as const;

// A picture with its colour form or its skin tone. Up to 5 of them join into one
// emoji. The length has a limit: a joiner and a tag character do not show.
const PICTURE =
  "\\p{Extended_Pictographic}(?:\\ufe0f|\\p{Emoji_Modifier}\\ufe0f?)?";
const EMOJI = new RegExp(
  `^(?:\\p{Regional_Indicator}{2}|[0-9#*]\\ufe0f?\\u20e3|\\u{1f3f4}[\\u{e0030}-\\u{e0039}\\u{e0061}-\\u{e007a}]{3,6}\\u{e007f}|${PICTURE}(?:\\u200d${PICTURE}){0,4})$`,
  "u",
);

/** The text is exactly one emoji. */
export const isEmoji = (text: string) => EMOJI.test(text);

/** The emoji of a reaction. Another text shows its hidden characters. */
export const emojiText = (text: string) =>
  isEmoji(text) ? text : nameText(text, 12);

/** The same emoji, with or without the mark for its colour form. */
export const sameEmoji = (a: string, b: string) =>
  a.replaceAll("\ufe0f", "") === b.replaceAll("\ufe0f", "");
