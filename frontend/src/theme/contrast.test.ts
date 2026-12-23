import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { luminance, parseColor } from "../test/color";

/**
 * WCAG 2.2 AA contrast of the token pairs that the components use, in the
 * light and the dark scheme. The values come from tokens.css (TASK-73).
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

/** A colour over an opaque background. An rgba() colour blends. */
function over(value: string | undefined, bg: Rgb): Rgb {
  const m = /rgba\(([^)]+)\)/.exec(value ?? "");
  if (!m) return rgb(value);
  const parts = (m[1] ?? "").split(",").map(Number);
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
  const c = (name: string) => rgb(t[name]);
  const bg = c("--hg-color-bg");
  const card = c("--hg-color-surface");
  const text = c("--hg-color-text");
  const on = (name: string, base: Rgb) => over(t[name], base);

  const pairs: [string, Rgb, Rgb, number][] = [
    ["text on page", text, bg, 4.5],
    ["text on card", text, card, 4.5],
    ["muted text on card", c("--hg-color-text-muted"), card, 4.5],
    ["muted text on page", c("--hg-color-text-muted"), bg, 4.5],
    [
      "muted text on navigation",
      c("--hg-color-text-muted"),
      c("--hg-color-nav-bg"),
      4.5,
    ],
    ["navigation text", c("--hg-color-nav-text"), c("--hg-color-nav-bg"), 4.5],
    ["primary text on card", c("--hg-color-primary-text"), card, 4.5],
    ["primary text on page", c("--hg-color-primary-text"), bg, 4.5],
    [
      "primary text on primary tint",
      c("--hg-color-primary-text"),
      on("--hg-color-primary-tint-strong", card),
      4.5,
    ],
    [
      "button text on primary fill",
      c("--hg-color-on-primary"),
      c("--hg-color-primary-fill"),
      4.5,
    ],
    [
      "button text on primary fill (hover)",
      c("--hg-color-on-primary"),
      c("--hg-color-primary-fill-hover"),
      4.5,
    ],
    ["error text on card", c("--hg-color-error-text"), card, 4.5],
    [
      "error text on error tint",
      c("--hg-color-error-text"),
      on("--hg-color-error-tint", card),
      4.5,
    ],
    [
      "warning text on warning tint",
      c("--hg-color-warning-text"),
      on("--hg-color-warning-tint", card),
      4.5,
    ],
    [
      "success text on success tint",
      c("--hg-color-success-text"),
      on("--hg-color-success-tint", card),
      4.5,
    ],
    [
      "info text on info tint",
      c("--hg-color-info-text"),
      on("--hg-color-info-tint", card),
      4.5,
    ],
    ["text on neutral tint", text, on("--hg-color-neutral-tint", card), 4.5],
    ["control border on card", c("--hg-color-border-control"), card, 3],
    // The bars of the invocation summary chart (non-text: 3:1).
    ["rule bar (success text) on card", c("--hg-color-success-text"), card, 3],
    [
      "fallback bar (warning text) on card",
      c("--hg-color-warning-text"),
      card,
      3,
    ],
    ["code bar (accent text) on card", c("--hg-color-accent-text"), card, 3],
    [
      "conversation bar (info text) on card",
      c("--hg-color-info-text"),
      card,
      3,
    ],
    ["focus ring on page", c("--hg-color-focus"), bg, 3],
    ["focus ring on card", c("--hg-color-focus"), card, 3],
    ["text on sunken surface", text, c("--hg-color-surface-sunken"), 4.5],
    ["text on code surface", text, c("--hg-color-surface-code"), 4.5],
    [
      "text on an added diff line",
      text,
      on("--hg-color-diff-add", c("--hg-color-surface-code")),
      4.5,
    ],
    [
      "text on a removed diff line",
      text,
      on("--hg-color-diff-del", c("--hg-color-surface-code")),
      4.5,
    ],
  ];

  // The cards of a machine agent (TASK-210.22): each gradient stop.
  for (const tone of ["ask", "critical"])
    for (const stop of ["1", "2", "3"])
      for (const part of ["text", "label"])
        pairs.push([
          `${tone} card ${part} on stop ${stop}`,
          c(`--hg-card-${tone}-${part}`),
          c(`--hg-card-${tone}-${stop}`),
          4.5,
        ]);
  for (const tone of ["ask", "critical"])
    pairs.push([
      `${tone} card button`,
      c(`--hg-card-${tone}-on-fill`),
      c(`--hg-card-${tone}-fill`),
      4.5,
    ]);

  it.each(pairs)("%s", (_label, fg, back, min) => {
    expect(ratio(fg, back)).toBeGreaterThanOrEqual(min);
  });

  it("keeps the decorative divider visible", () => {
    expect(ratio(on("--hg-color-divider", card), card)).toBeGreaterThan(1.1);
  });
});

// The translucent fills of the dark scheme (TASK-231.7) over the lightest
// place of the page: the centre of the blue field, with a dot of the grid.
// The strongest point of the grain lies on the fill.
describe("dark surfaces over the lightest place of the page", () => {
  const field: Rgb = [38, 38, 58];
  const grain = "rgba(255, 255, 255, 0.0157)";
  const page = over(grain, over("rgba(255, 255, 255, 0.06)", field));
  const fill = (name: string) => {
    const value = dark[name] ?? "";
    const colour = /(rgba\([^)]+\)|#[0-9a-f]{6})\s*$/.exec(value)?.[1];
    if (!colour) throw new Error(`no plain colour in ${name}: ${value}`);
    return over(grain, over(colour, page));
  };
  const card = fill("--hg-card-fill");

  const surfaces: [string, Rgb][] = [
    ["page", page],
    ["glass", fill("--hg-glass-fill")],
    ["card", card],
    ["menu", fill("--hg-menu-fill")],
    ["popover", fill("--hg-popover-fill")],
    ["bubble", fill("--hg-bubble")],
    ["button on a card", over(dark["--hg-button-fill-hover"], card)],
    ["tile on a card", over(dark["--hg-tile-fill"], card)],
  ];
  const texts = ["text", "text-muted", "primary-text", "error-text"];

  it.each(surfaces.flatMap(([on, back]) => texts.map((t) => [t, on, back])))(
    "%s on %s",
    (text, _on, back) => {
      const colour = rgb(dark[`--hg-color-${text as string}`]);
      expect(ratio(colour, back as Rgb)).toBeGreaterThanOrEqual(4.5);
    },
  );
});
