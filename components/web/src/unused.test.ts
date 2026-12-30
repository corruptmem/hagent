/**
 * TASK-292.39: no help text and no motion rule without a user.
 */
import fs from "node:fs";
import { describe, expect, it } from "vitest";
import { NOTES, TERMS } from "./help";

const motion = fs.readFileSync("src/theme/motion.css", "utf8");

const sources = import.meta.glob<string>(
  ["./**/*.{ts,tsx}", "!./**/*.test.{ts,tsx}", "!./test/**", "!./help.ts"],
  { query: "?raw", import: "default", eager: true },
);
const code = Object.values(sources).join("\n");

/** True when the code has `word` as a whole class name or identifier. */
const named = (word: string) =>
  new RegExp(`(?<![\\w-])${word.replaceAll(".", "\\.")}(?![\\w-])`).test(code);

describe("texts and rules of the UI", () => {
  it("uses each note", () => {
    const unused = Object.keys(NOTES).filter((k) => !named(`NOTES.${k}`));
    expect(unused).toEqual([]);
  });

  it("uses each term", () => {
    const unused = Object.keys(TERMS).filter((k) => !code.includes(`"${k}"`));
    expect(unused).toEqual([]);
  });

  it("has a user for each class and animation of the motion rules", () => {
    const rules = motion.replace(/\/\*[\s\S]*?\*\//g, "");
    const classes = new Set(
      [...rules.matchAll(/\.([a-z][\w-]*)/g)].map((m) => m[1] ?? ""),
    );
    expect(classes.size).toBeGreaterThan(5);
    expect([...classes].filter((c) => !named(c))).toEqual([]);
    const frames = [...rules.matchAll(/@keyframes ([\w-]+)/g)].map(
      (m) => m[1] ?? "",
    );
    const played = rules.replace(/@keyframes [\w-]+/g, "");
    expect(frames.filter((f) => !new RegExp(`${f}\\b`).test(played))).toEqual(
      [],
    );
  });
});
