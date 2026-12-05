import { describe, expect, it } from "vitest";
import {
  ago,
  chatTime,
  clockTime,
  dayLabel,
  formatCount,
  formatTokens,
  sameMinute,
} from "./format";

describe("number and time formats (task-56)", () => {
  it("writes counts with thousands separators and tokens in short form", () => {
    expect(formatCount(1234567)).toBe("1,234,567");
    expect(formatTokens(950)).toBe("950");
    expect(formatTokens(9999)).toBe("9,999");
    expect(formatTokens(12_400)).toBe("12k");
    expect(formatTokens(15_311_150)).toBe("15.3M");
  });

  it("writes a past time relative to now", () => {
    const now = Date.parse("2026-11-24T12:00:00Z");
    expect(ago("2026-11-24T11:59:30Z", now)).toBe("just now");
    expect(ago("2026-11-24T11:55:00Z", now)).toBe("5 min ago");
    expect(ago("2026-11-24T09:00:00Z", now)).toBe("3 h ago");
    expect(ago("2026-11-20T12:00:00Z", now)).toBe("4 d ago");
  });

  it("names today and yesterday", () => {
    const now = new Date();
    const yesterday = new Date(now);
    yesterday.setDate(now.getDate() - 1);
    expect(dayLabel(now.toISOString(), now)).toBe("Today");
    expect(dayLabel(yesterday.toISOString(), now)).toBe("Yesterday");
  });
});

describe("chat times (TASK-162 review S3)", () => {
  // Local times, so that the test passes in each time zone. Tue 1 Dec 2026.
  const at = (month: number, day: number, h: number, m: number) =>
    new Date(2026, month - 1, day, h, m).toISOString();
  const ref = at(12, 1, 12, 0);

  it("shows HH:MM on the day of the reference", () => {
    expect(chatTime(at(12, 1, 9, 15), ref)).toBe("09:15");
    expect(chatTime(at(12, 1, 0, 3), ref)).toBe("00:03");
  });

  it("names the weekday within a week", () => {
    expect(chatTime(at(11, 30, 23, 58), ref)).toBe("Mon 23:58");
    expect(chatTime(at(11, 25, 9, 15), ref)).toBe("Wed 09:15");
    // The next day, for example a next due time.
    expect(chatTime(at(12, 2, 7, 0), ref)).toBe("Wed 07:00");
  });

  it("names the date a week ago or more", () => {
    expect(chatTime(at(11, 24, 9, 15), ref)).toBe("24 Nov 09:15");
    expect(chatTime(at(10, 1, 9, 15), ref)).toBe("1 Oct 09:15");
  });

  it("uses now as the reference by default", () => {
    expect(chatTime(new Date().toISOString())).toMatch(/^\d\d:\d\d$/);
  });

  it("compares instants by the minute", () => {
    expect(sameMinute(at(12, 1, 9, 0), at(11, 30, 9, 0))).toBe(false);
    expect(
      sameMinute("2026-12-01T09:00:05+00:00", "2026-12-01T09:00:55+00:00"),
    ).toBe(true);
  });

  it("keeps the seconds in the clock times of the inspect screens (N4)", () => {
    expect(clockTime("2026-11-30T14:05:09Z")).toContain("09");
  });
});
