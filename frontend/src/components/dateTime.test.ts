import { describe, expect, it } from "vitest";
import { formatDate } from "./dateTime";

const AT = "2026-11-30T14:05:09Z";

describe("formatDate", () => {
  it("formats in the browser locale", () => {
    const expected = new Intl.DateTimeFormat(undefined, {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    }).format(new Date(AT));
    expect(formatDate(AT, "time")).toBe(expected);
  });

  it("shows seconds in clock times", () => {
    expect(formatDate(AT, "time")).toContain("09");
    expect(formatDate(AT, "dateTime")).toContain("09");
    expect(formatDate(AT, "readable")).toContain("09");
  });

  it("takes a Date, a number or an ISO text", () => {
    const text = formatDate(AT);
    expect(formatDate(new Date(AT))).toBe(text);
    expect(formatDate(Date.parse(AT))).toBe(text);
  });
});
