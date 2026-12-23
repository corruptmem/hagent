import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ChangeList } from "./defaults";
import { sameValue } from "./defaultsContext";

describe("setting values", () => {
  it("lists each change with both values", () => {
    render(
      <ChangeList
        changes={[
          { path: "limits.count", old: 7, new: 5 },
          { path: "on", old: true, new: false },
        ]}
      />,
    );
    expect(screen.getAllByRole("listitem").map((i) => i.textContent)).toEqual([
      "limits.count: 7 → 5",
      "on: on → off",
    ]);
  });

  it("compares JSON values deeply", () => {
    expect(sameValue({ a: [1, { b: 2 }] }, { a: [1, { b: 2 }] })).toBe(true);
    expect(sameValue({ a: 1, b: 2 }, { b: 2, a: 1 })).toBe(true);
    expect(sameValue([1], [1, 2])).toBe(false);
    expect(sameValue(null, {})).toBe(false);
  });
});
