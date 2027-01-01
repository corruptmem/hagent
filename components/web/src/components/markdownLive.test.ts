import { expect, it } from "vitest";
import { closeMarkdown } from "./markdownLive";

it.each([
  ["Open **the do", "Open **the do**"],
  ["Open **the door*", "Open **the door**"],
  ["Open **", "Open "],
  ["Open **the** door, 2 * 3", "Open **the** door, 2 * 3"],
  ["Use `ls -", "Use `ls -`"],
  ["See [the page](https://exa", "See the page"],
  ["Rooms:\n- Hall\n-", "Rooms:\n- Hall"],
  ["Rooms:\n\n| Room | Te", "Rooms:\n"],
  ["```\na **b", "```\na **b"],
  ["Set a_b and *now", "Set a_b and *now*"],
])("shows %j as %j while it grows", (text, shown) => {
  expect(closeMarkdown(text)).toBe(shown);
});
