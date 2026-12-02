import { describe, expect, it } from "vitest";
import { isInvocationId } from "./invocationId";

const AGENT = "a".repeat(32);

describe("isInvocationId", () => {
  it("accepts the three forms", () => {
    expect(isInvocationId("0".repeat(32))).toBe(true);
    expect(isInvocationId(`code-${AGENT}-7`)).toBe(true);
    expect(isInvocationId(`code-${AGENT}-7-cache`)).toBe(true);
  });

  it("refuses other values", () => {
    for (const bad of [
      undefined,
      7,
      "",
      "A".repeat(32),
      "0".repeat(31),
      "code-xyz-1",
      `code-${AGENT}-`,
      `code-${AGENT}-x`,
      `code-${AGENT}-1-cachex`,
      `code-${AGENT}-1-other`,
      `code-${AGENT}-${"1".repeat(19)}`,
    ]) {
      expect(isInvocationId(bad)).toBe(false);
    }
  });
});
