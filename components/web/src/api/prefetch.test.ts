import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";
import { makeAgent, AGENT_ID } from "../test/fakeApi";
import { agentsQuery } from "./queries";
import { KINDS_KEY, forgetKind, knownKind } from "./prefetch";

describe("the known kind of an agent (TASK-185)", () => {
  it("does not trust a stored kind when the cached agents list lacks the agent", () => {
    window.localStorage.setItem(
      KINDS_KEY,
      JSON.stringify({ [AGENT_ID]: "machine", other: "machine" }),
    );
    const client = new QueryClient();
    expect(knownKind(client, "other")).toBe("machine");
    client.setQueryData(agentsQuery().queryKey, {
      agents: [{ ...makeAgent(), kind: "machine" }],
    });
    expect(knownKind(client, AGENT_ID)).toBe("machine");
    expect(knownKind(client, "other")).toBeUndefined();
    forgetKind("other");
    expect(window.localStorage.getItem(KINDS_KEY)).toBe(
      JSON.stringify({ [AGENT_ID]: "machine" }),
    );
  });
});
