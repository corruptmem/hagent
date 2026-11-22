import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { luminance, parseColor } from "./haTheme";

/**
 * WCAG 2.2 AA contrast of the token pairs that the components use, with
 * the HA default light and dark themes. The values come from tokens.css.
 */

const css = readFileSync(join(import.meta.dirname, "tokens.css"), "utf8");

function block(selector: string): Record<string, string> {
  const start = css.indexOf(`${selector} {`);
  const end = css.indexOf("}", start);
  const vars: Record<string, string> = {};
  for (const m of css.slice(start, end).matchAll(/(--[\w-]+):\s*([^;]+);/g)) {
    if (m[1] && m[2]) vars[m[1]] = m[2].trim();
  }
  return vars;
}

type Rgb = [number, number, number];

function rgb(value: string | undefined): Rgb {
  const parsed = value ? parseColor(value) : null;
  if (!parsed) throw new Error(`not a colour: ${String(value)}`);
  return parsed;
}

/** `color-mix(in srgb, a p%, b)`. */
function mix(a: Rgb, b: Rgb, p: number): Rgb {
  return a.map((c, i) => c * p + (b[i] ?? 0) * (1 - p)) as Rgb;
}

/** An rgba() colour over an opaque background. */
function over(value: string, bg: Rgb): Rgb {
  const m = /rgba\(([^)]+)\)/.exec(value);
  const parts = (m?.[1] ?? "").split(",").map(Number);
  const alpha = parts[3] ?? 1;
  return mix(rgb(value), bg, alpha);
}

function ratio(a: Rgb, b: Rgb): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [
    number,
    number,
  ];
  return (hi + 0.05) / (lo + 0.05);
}

const light = block(":root");
const dark = { ...light, ...block(':root[data-scheme="dark"]') };

describe.each([
  ["light", light],
  ["dark", dark],
])("%s scheme", (_name, t) => {
  const pct = (name: string) => parseFloat(t[name] ?? "") / 100;
  const ink = rgb(t["--hg-ink"]);
  const bg = rgb(t["--primary-background-color"]);
  const card = rgb(t["--card-background-color"]);
  const text = rgb(t["--primary-text-color"]);
  const status = (color: string, mixVar: string) =>
    mix(rgb(t[color]), ink, pct(mixVar));
  const tint = (color: string, p: number, base: Rgb) =>
    mix(rgb(t[color]), base, p);

  const pairs: [string, Rgb, Rgb, number][] = [
    ["text on page", text, bg, 4.5],
    ["text on card", text, card, 4.5],
    ["muted text on card", rgb(t["--secondary-text-color"]), card, 4.5],
    ["muted text on page", rgb(t["--secondary-text-color"]), bg, 4.5],
    [
      "primary text on card",
      status("--primary-color", "--hg-mix-primary"),
      card,
      4.5,
    ],
    [
      "primary text on primary tint",
      status("--primary-color", "--hg-mix-primary"),
      tint("--primary-color", 0.14, card),
      4.5,
    ],
    [
      "button text on primary fill",
      rgb(t["--text-primary-color"]),
      mix(rgb(t["--primary-color"]), [0, 0, 0], 0.7),
      4.5,
    ],
    [
      "error text on card",
      status("--error-color", "--hg-mix-error"),
      card,
      4.5,
    ],
    [
      "error text on error tint",
      status("--error-color", "--hg-mix-error"),
      tint("--error-color", 0.14, card),
      4.5,
    ],
    [
      "warning text on warning tint",
      status("--warning-color", "--hg-mix-warning"),
      tint("--warning-color", 0.16, card),
      4.5,
    ],
    [
      "success text on success tint",
      status("--success-color", "--hg-mix-success"),
      tint("--success-color", 0.14, card),
      4.5,
    ],
    [
      "info text on info tint",
      status("--info-color", "--hg-mix-info"),
      tint("--info-color", 0.14, card),
      4.5,
    ],
    ["control border on card", mix(text, card, 0.5), card, 3],
    // The bars of the invocation summary chart (non-text: 3:1).
    [
      "rule bar (success text) on card",
      status("--success-color", "--hg-mix-success"),
      card,
      3,
    ],
    [
      "fallback bar (warning text) on card",
      status("--warning-color", "--hg-mix-warning"),
      card,
      3,
    ],
    [
      "focus ring on page",
      status("--primary-color", "--hg-mix-primary"),
      bg,
      3,
    ],
    [
      "text on sunken surface",
      text,
      rgb(t["--secondary-background-color"]),
      4.5,
    ],
  ];

  it.each(pairs)("%s", (_label, fg, back, min) => {
    expect(ratio(fg, back)).toBeGreaterThanOrEqual(min);
  });

  it("keeps the decorative divider visible", () => {
    const divider = t["--divider-color"] ?? "";
    expect(ratio(over(divider, card), card)).toBeGreaterThan(1.1);
  });
});
