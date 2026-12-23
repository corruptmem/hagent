import { describe, expect, it } from "vitest";
import { isInvocationId } from "./invocationId";

const ID = "0123456789abcdef".repeat(2);

describe("isInvocationId", () => {
  it("accepts 32 hex characters only", () => {
    expect(isInvocationId(ID)).toBe(true);
    for (const value of [
      ID.toUpperCase(),
      ID.slice(1),
      `${ID}0`,
      // The ID of a turn of the removed code harness.
      `code-${ID}-12`,
      `../${ID}`,
      "",
      null,
      7,
    ])
      expect(isInvocationId(value)).toBe(false);
  });
});
