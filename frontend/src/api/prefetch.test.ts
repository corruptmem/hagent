import { QueryClient } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AGENT_ID, HARNESSES, fakeApi, makeAgent } from "../test/fakeApi";
import { storeHarnesses } from "./harnessStore";
import { agentsQuery } from "./queries";
import { KINDS_KEY, forgetKind, knownKind, prefetchChat } from "./prefetch";
import { transcriptKeys } from "./transcript";

const CONVERSATION = {
  agent_id: AGENT_ID,
  running: false,
  pending_chat: [],
  turns: [],
  next_before: null,
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("chat prefetch (TASK-185)", () => {
  it("does not fetch a stale cached page again: the loader runs on each search change", async () => {
    window.localStorage.setItem(
      KINDS_KEY,
      JSON.stringify({ [AGENT_ID]: "code" }),
    );
    // The descriptors of the last visit (TASK-208.3).
    storeHarnesses(HARNESSES);
    const { calls } = fakeApi();
    const client = new QueryClient();
    client.setQueryData(transcriptKeys.head(AGENT_ID), CONVERSATION);
    await client.invalidateQueries({ refetchType: "none" });
    prefetchChat(client, AGENT_ID);
    prefetchChat(client, AGENT_ID);
    await new Promise((r) => setTimeout(r, 0));
    expect(calls).toHaveLength(0);
  });

  it("fetches the page when the cache has none", async () => {
    window.localStorage.setItem(
      KINDS_KEY,
      JSON.stringify({ [AGENT_ID]: "code" }),
    );
    // The descriptors of the last visit (TASK-208.3).
    storeHarnesses(HARNESSES);
    const { calls } = fakeApi();
    prefetchChat(new QueryClient(), AGENT_ID);
    await new Promise((r) => setTimeout(r, 0));
    expect(calls.map((c) => c.path)).toEqual([
      `/api/agents/${AGENT_ID}/conversation?parts=brief`,
    ]);
  });

  it("does not trust a stored kind when the cached agents list lacks the agent", () => {
    window.localStorage.setItem(
      KINDS_KEY,
      JSON.stringify({ [AGENT_ID]: "code", other: "code" }),
    );
    const client = new QueryClient();
    expect(knownKind(client, "other")).toBe("code");
    client.setQueryData(agentsQuery().queryKey, [
      { ...makeAgent(), kind: "code" },
    ]);
    expect(knownKind(client, AGENT_ID)).toBe("code");
    expect(knownKind(client, "other")).toBeUndefined();
    forgetKind("other");
    expect(window.localStorage.getItem(KINDS_KEY)).toBe(
      JSON.stringify({ [AGENT_ID]: "code" }),
    );
  });
});
