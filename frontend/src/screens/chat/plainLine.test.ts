import { describe, expect, it } from "vitest";
import { plainLine } from "./plainLine";

describe("plainLine", () => {
  it("removes heading, bold, code and link marks", () => {
    expect(plainLine("## **Done**: set `21 °C` in [the hall](http://x)")).toBe(
      "Done: set 21 °C in the hall",
    );
  });

  it("removes __ emphasis at a word boundary", () => {
    expect(plainLine("__Heating on__ for the hall")).toBe(
      "Heating on for the hall",
    );
  });

  it("keeps __ inside identifiers", () => {
    expect(plainLine("ran __init__ for light.__x__")).toBe(
      "ran __init__ for light.__x__",
    );
    expect(plainLine("`__init__` ran")).toBe("__init__ ran");
  });

  it("gives an empty text for no line", () => {
    expect(plainLine(null)).toBe("");
    expect(plainLine(undefined)).toBe("");
  });
});
