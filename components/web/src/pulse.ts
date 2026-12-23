/**
 * The live responsiveness feed of the app (TASK-231.1, docs/api.md
 * "Change events", topic `pulse`).
 *
 * A **pulse** is the longest pause of the event loop of the app in one
 * second, in ms. The change-event WebSocket (`src/events.ts`) sends one
 * pulse each second, and the `ready` message brings the pulses of the last
 * 120 s. This module keeps them in one store outside React. Only the
 * components that show the pulse (the status pill, its popover and the
 * System health page) read the store, with `usePulse`. So a pulse does not
 * render the other screens again.
 */
import { useEffect, useState, useSyncExternalStore } from "react";

/** The pulses that the store keeps: the 2 min chart of the health page. */
export const PULSE_HISTORY = 120;
/** The pulses of the popover chart (40 s). */
export const POPOVER_PULSES = 40;
/** A pause above this is Slow. */
export const SLOW_MS = 150;
/** The stall threshold before the app sends its own (the default). */
export const DEFAULT_STALL_MS = 500;
/** No pulse for this long on an open socket: the app stalls now. */
export const GAP_MS = 3000;

export type ConnectionState = "connecting" | "open" | "closed";

export interface PulseState {
  /** The pulses, oldest first. `null`: no value for that second. */
  values: readonly (number | null)[];
  /** A pause above this is a stall (the setting `stall_threshold_ms`). */
  stallMs: number;
  /** `Date.now()` of the last pulse or ready message. */
  lastAt: number | null;
  connection: ConnectionState;
}

let state: PulseState = {
  values: [],
  stallMs: DEFAULT_STALL_MS,
  lastAt: null,
  connection: "connecting",
};
const listeners = new Set<() => void>();

function set(next: PulseState) {
  state = next;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function numberOrNull(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** The `ready` message: replace the pulses with the history of the app. */
export function pulseReady(data: Record<string, unknown> | undefined) {
  const pulses = Array.isArray(data?.pulses) ? data.pulses : [];
  set({
    values: pulses.map(numberOrNull).slice(-PULSE_HISTORY),
    stallMs: numberOrNull(data?.stall_ms) ?? state.stallMs,
    lastAt: Date.now(),
    connection: "open",
  });
}

/** One `pulse` message. */
export function pulseTick(data: Record<string, unknown> | undefined) {
  const ms = numberOrNull(data?.ms);
  set({
    values: [...state.values, ms].slice(-PULSE_HISTORY),
    stallMs: numberOrNull(data?.stall_ms) ?? state.stallMs,
    lastAt: Date.now(),
    connection: "open",
  });
}

/** The state of the change-event socket. */
export function pulseConnection(connection: ConnectionState) {
  if (connection !== state.connection) set({ ...state, connection });
}

/** The page is visible again (for example a phone after sleep). The
 * timers and the socket can wake late, so the time with no pulse starts
 * again: a sleep is no stall. */
export function pulseResume() {
  if (state.lastAt != null) set({ ...state, lastAt: Date.now() });
}

/** The current state of the store. */
export function pulseSnapshot(): PulseState {
  return state;
}

/** For tests: start again with no pulses. */
export function resetPulse() {
  set({
    values: [],
    stallMs: DEFAULT_STALL_MS,
    lastAt: null,
    connection: "connecting",
  });
}

/**
 * The pulse store and the current time. The time moves each second, so a
 * missing pulse shows as a growing pause.
 */
export function usePulse(): { pulse: PulseState; now: number } {
  const pulse = useSyncExternalStore(subscribe, pulseSnapshot);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => {
      setNow(Date.now());
    }, 1000);
    return () => {
      clearInterval(timer);
    };
  }, []);
  return { pulse, now: Math.max(now, pulse.lastAt ?? 0) };
}

export type Health = "healthy" | "slow" | "stalled" | "connecting" | "offline";

export const HEALTH_WORD: Record<Health, string> = {
  healthy: "Healthy",
  slow: "Slow",
  stalled: "Stalled",
  connecting: "Connecting",
  offline: "Offline",
};

export interface PulseSummary {
  health: Health;
  /** The current pause in ms: the last pulse, or the time with no pulse. */
  nowMs: number | null;
  /** The values of the window, oldest first. */
  window: readonly (number | null)[];
  averageMs: number | null;
  slowestMs: number | null;
}

/**
 * The status of the app from the pulses of the last `size` seconds:
 *
 * - Stalled: a pulse above the stall threshold, or no pulse for `GAP_MS`
 *   on an open socket.
 * - Slow: a pulse above `SLOW_MS`.
 * - Healthy: else.
 * - Connecting or Offline: the socket is not open, or no pulse came yet.
 */
export function summarize(
  pulse: PulseState,
  now: number,
  size: number = POPOVER_PULSES,
): PulseSummary {
  const window = pulse.values.slice(-size);
  const known = window.filter((v): v is number => v != null);
  const gap = pulse.lastAt == null ? null : now - pulse.lastAt;
  const stalledNow = pulse.connection === "open" && gap != null && gap > GAP_MS;
  const last = known.length ? window[window.length - 1] : null;
  const nowMs = stalledNow ? gap : (last ?? null);
  const slowest =
    known.length || stalledNow ? Math.max(...known, nowMs ?? 0) : null;
  const averageMs = known.length
    ? Math.round(known.reduce((a, b) => a + b, 0) / known.length)
    : null;
  let health: Health;
  if (pulse.connection === "closed") health = "offline";
  else if (stalledNow) health = "stalled";
  else if (pulse.connection !== "open" || !known.length) health = "connecting";
  else if ((slowest ?? 0) > pulse.stallMs) health = "stalled";
  else if ((slowest ?? 0) > SLOW_MS) health = "slow";
  else health = "healthy";
  return { health, nowMs, window, averageMs, slowestMs: slowest };
}

/** The tone of a status (`StatusChip` tones). */
export const HEALTH_TONE: Record<
  Health,
  "success" | "warning" | "error" | "neutral"
> = {
  healthy: "success",
  slow: "warning",
  stalled: "error",
  connecting: "neutral",
  offline: "neutral",
};

/** The colour class of one chart bar. */
export function barTone(ms: number, stallMs: number): string {
  if (ms > stallMs) return "stall";
  if (ms > SLOW_MS) return "slow";
  if (ms > 60) return "busy";
  return "calm";
}

/** "12 ms", "13.6 s" from 10 s, or "–" with no value. */
export function formatMs(ms: number | null): string {
  if (ms == null) return "–";
  if (ms >= 10_000) return `${(ms / 1000).toFixed(1)} s`;
  return `${String(Math.round(ms))} ms`;
}

/** The smallest height of a bar in px, so that each value shows. */
const MIN_BAR_PX = 3;

/**
 * The height of a value in px: a square-root scale up to `top`, the top of
 * the chart. A square root keeps short pauses visible next to a long
 * stall, and a long stall still shows its size.
 */
export function barHeight(ms: number, top: number, height: number): number {
  const ratio = top > 0 ? Math.sqrt(Math.max(ms, 0) / top) : 0;
  const px = Math.max(MIN_BAR_PX, Math.min(height, ratio * height));
  return Math.round(px * 10) / 10;
}

/**
 * The value at the top of a chart: its largest value, but at least the
 * stall threshold. So a chart with no stall has the same scale each time,
 * and a stall fills the chart.
 */
export function chartTop(
  values: readonly (number | null)[],
  stallMs: number,
): number {
  return Math.max(stallMs, ...values.map((ms) => ms ?? 0));
}
