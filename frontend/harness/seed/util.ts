// Shared helpers of the harness seed: a fixed clock, a seeded random
// source and IDs. All seed data is synthetic. It names no real person or
// home.

/** The fixed time of the harness. The browser clock is set to it. */
export const NOW = Date.parse("2026-11-30T12:00:00Z");

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
export { MINUTE, HOUR, DAY };

/** An ISO time `ms` before NOW. */
export function ago(ms: number): string {
  return new Date(NOW - ms).toISOString().replace(".000Z", "+00:00");
}

/** An ISO time at `ms` since the epoch. */
export function iso(ms: number): string {
  return new Date(ms).toISOString().replace(".000Z", "+00:00");
}

/** A seeded random source (mulberry32), so that each run is the same. */
export function rng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** A 32-character hex ID from a tag and a number. */
export function hexId(tag: number, n: number): string {
  const head = tag.toString(16).padStart(4, "0");
  const tail = n.toString(16).padStart(8, "0");
  return (head + "0".repeat(20) + tail).slice(0, 32);
}

/** A 40-character commit ID. */
export function sha(n: number): string {
  let out = "";
  let x = (n + 1) * 2654435761;
  while (out.length < 40) {
    x = (x * 1103515245 + 12345) % 2147483648;
    out += x.toString(16).padStart(8, "0");
  }
  return out.slice(0, 40);
}

export function pick<T>(random: () => number, items: readonly T[]): T {
  const item = items[Math.floor(random() * items.length)];
  if (item === undefined) throw new Error("empty list");
  return item;
}

export function round(value: number, digits = 6): number {
  const f = 10 ** digits;
  return Math.round(value * f) / f;
}
