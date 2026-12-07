import { act, renderHook } from "@testing-library/react";
import type { AnimationEvent } from "react";
import { describe, expect, it } from "vitest";
import { FRESH_MAX, nextFresh, useFreshKeys } from "./useFreshKeys";

const START = { keys: null, fresh: new Set<string>() };

function fresh(steps: string[][]): string[] {
  let state = nextFresh(START, steps[0] ?? []);
  for (const keys of steps.slice(1)) state = nextFresh(state, keys);
  return [...state.fresh];
}

describe("nextFresh", () => {
  it("does not animate the first load", () => {
    expect(fresh([["a", "b", "c"]])).toEqual([]);
  });

  it("animates a key that arrives at the end", () => {
    expect(
      fresh([
        ["a", "b"],
        ["a", "b", "c"],
      ]),
    ).toEqual(["c"]);
  });

  it("does not animate an older page above the known keys", () => {
    expect(
      fresh([
        ["c", "d"],
        ["a", "b", "c", "d"],
      ]),
    ).toEqual([]);
  });

  it("does not animate on a refetch with the same keys", () => {
    expect(
      fresh([
        ["a", "b"],
        ["a", "b"],
        ["a", "b"],
      ]),
    ).toEqual([]);
  });

  it("does not animate a batch over the limit", () => {
    const many = Array.from(
      { length: FRESH_MAX + 1 },
      (_, i) => `n${String(i)}`,
    );
    expect(fresh([["a"], ["a", ...many]])).toEqual([]);
  });

  it("does not animate a row that replaces a pending row", () => {
    expect(fresh([["a"], ["a", "pending"], ["a", "turn"]])).toEqual([]);
  });

  it("animates the pending row itself", () => {
    expect(fresh([["a"], ["a", "pending"]])).toEqual(["pending"]);
  });

  it("does not animate when the whole list changes", () => {
    expect(
      fresh([
        ["a", "b"],
        ["x", "y"],
      ]),
    ).toEqual([]);
  });

  it("drops a fresh key that leaves the list", () => {
    expect(fresh([["a"], ["a", "b"], ["a"]])).toEqual([]);
  });
});

describe("useFreshKeys", () => {
  it("waits for the list to be ready and clears a key after its animation", () => {
    const { result, rerender } = renderHook(
      ({ keys, ready }: { keys: string[]; ready: boolean }) =>
        useFreshKeys(keys, ready),
      { initialProps: { keys: [] as string[], ready: false } },
    );
    rerender({ keys: ["a", "b"], ready: true });
    expect(result.current.isFresh("a")).toBe(false);
    rerender({ keys: ["a", "b", "c"], ready: true });
    expect(result.current.isFresh("c")).toBe(true);

    const target = {};
    act(() => {
      result.current.onEnd("c")({
        target,
        currentTarget: target,
      } as unknown as AnimationEvent);
    });
    expect(result.current.isFresh("c")).toBe(false);
  });

  it("ignores the end of a child animation", () => {
    const { result, rerender } = renderHook(
      ({ keys }: { keys: string[] }) => useFreshKeys(keys, true),
      { initialProps: { keys: ["a"] } },
    );
    rerender({ keys: ["a", "b"] });
    act(() => {
      result.current.onEnd("b")({
        target: {},
        currentTarget: {},
      } as unknown as AnimationEvent);
    });
    expect(result.current.isFresh("b")).toBe(true);
  });
});
