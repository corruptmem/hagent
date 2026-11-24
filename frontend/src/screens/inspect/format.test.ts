import { describe, expect, it } from "vitest";
import { agentTabOf } from "../agentTabs";
import { ago, dayLabel, formatCount, formatTokens } from "./format";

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

describe("agent tabs", () => {
  it("finds the group and the label of each agent screen", () => {
    const id = "a".repeat(32);
    expect(agentTabOf(`/agents/${id}`, id)).toEqual({
      group: "Setup",
      label: "Definition",
    });
    expect(
      agentTabOf(`/agents/${id}/invocations/${"b".repeat(32)}`, id),
    ).toEqual({ group: "Activity", label: "Invocations" });
    expect(agentTabOf(`/agents/${id}/chat`, id)?.label).toBe("Chat");
    expect(agentTabOf("/knowledge", id)).toBeNull();
  });
});
