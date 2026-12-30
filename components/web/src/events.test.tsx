import {
  InfiniteQueryObserver,
  QueryClient,
  QueryClientProvider,
  QueryObserver,
} from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { machineChatKeys } from "./api/machineChat";
import { keys } from "./api/queries";
import source from "./events.ts?raw";
import { useChangeEvents } from "./events";
import { pulseSnapshot } from "./pulse";
import { FakeWebSocket } from "./test/setup";

describe("change events", () => {
  it("joins the events of a machine chat (TASK-210.27)", async () => {
    vi.useFakeTimers();
    const client = new QueryClient();
    const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
    let [requests, running, most] = [0, 0, 0];
    let state = 0;
    const list = new InfiniteQueryObserver(client, {
      queryKey: machineChatKeys.agent("m1"),
      queryFn: async () => {
        requests += 1;
        running += 1;
        most = Math.max(most, running);
        const now = state;
        await new Promise((resolve) => setTimeout(resolve, 100));
        running -= 1;
        return now;
      },
      initialPageParam: 0,
      getNextPageParam: (_, pages) => pages.length,
    });
    const stop = list.subscribe(() => undefined);
    await wait(100);
    for (let n = 0; n < 2; n += 1) {
      void list.fetchNextPage();
      await wait(100);
    }
    expect(requests).toBe(3);
    const { unmount } = renderHook(
      () => {
        useChangeEvents();
      },
      {
        wrapper: ({ children }: { children: ReactNode }) => (
          <QueryClientProvider client={client}>{children}</QueryClientProvider>
        ),
      },
    );
    const socket = FakeWebSocket.instances[0];
    if (!socket) throw new Error("no socket");
    requests = most = 0;
    for (state = 1; state <= 10; state += 1) {
      act(() => {
        socket.emit({ topic: "machine_chat", action: "traced", id: "m1" });
      });
      await wait(50);
    }
    await wait(5000);
    // The first event loads the 3 pages at once, and the others one time.
    expect({ requests, most }).toEqual({ requests: 6, most: 1 });
    // The last change is in the list.
    expect(list.getCurrentResult().data?.pages).toEqual([11, 11, 11]);
    unmount();
    stop();
    vi.useRealTimers();
  });

  /** The hook on a client of its own, with its event socket. */
  function hooked(client: QueryClient) {
    const { unmount } = renderHook(
      () => {
        useChangeEvents();
      },
      {
        wrapper: ({ children }: { children: ReactNode }) => (
          <QueryClientProvider client={client}>{children}</QueryClientProvider>
        ),
      },
    );
    const socket = FakeWebSocket.instances.at(-1);
    if (!socket) throw new Error("no socket");
    const emit = (topic: string, action: string, id = "") => {
      act(() => {
        socket.emit({ topic, action, id, data: {} });
      });
    };
    return { emit, unmount };
  }

  it("limits the reloads of each topic (TASK-292.41)", async () => {
    vi.useFakeTimers();
    const client = new QueryClient();
    const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
    let [requests, value] = [0, 0];
    const open = new QueryObserver(client, {
      queryKey: keys.agentOutputs("a1"),
      queryFn: async () => {
        requests += 1;
        const now = value;
        await new Promise((resolve) => setTimeout(resolve, 300));
        return now;
      },
    });
    const stop = open.subscribe(() => undefined);
    await wait(300);
    const { emit, unmount } = hooked(client);
    requests = 0;
    const seen = [open.getCurrentResult().data];
    for (let n = 1; n <= 40; n += 1) {
      value = n;
      emit("outputs", "changed", "a1");
      await wait(250);
      // Each second the screen has a newer value.
      if (n % 4 === 0) seen.push(open.getCurrentResult().data);
    }
    expect(requests).toBeLessThanOrEqual(11);
    for (let n = 2; n < seen.length; n += 1)
      expect(seen[n]).toBeGreaterThan(seen[n - 1] ?? 0);
    await wait(3000);
    expect(open.getCurrentResult().data).toBe(40);
    unmount();
    stop();
    vi.useRealTimers();
  });

  it("reloads a topic only through the reloader (TASK-292.41)", () => {
    // One direct call stays: the reload of all after a lost connection. A
    // topic calls `reloader.changed`, so that many events do not cancel each
    // load before it answers.
    expect(source.match(/\.invalidateQueries\(/g)).toHaveLength(1);
  });

  it.each([0, 300])(
    "shows a change from before the first ready (%i ms load)",
    async (slow) => {
      vi.useFakeTimers();
      const client = new QueryClient();
      const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
      let value = 1;
      const open = new QueryObserver(client, {
        queryKey: keys.agents,
        queryFn: async () => {
          const now = value;
          await new Promise((resolve) => setTimeout(resolve, slow));
          return now;
        },
      });
      const stop = open.subscribe(() => undefined);
      const { emit, unmount } = hooked(client);
      await wait(10);
      // The app changes before the socket listens, so no event follows.
      value = 2;
      emit("events", "ready");
      await wait(5000);
      expect(open.getCurrentResult().data).toBe(2);
      unmount();
      stop();
      vi.useRealTimers();
    },
  );

  it("reads the inbox again when an agent goes off (TASK-293.7)", () => {
    const client = new QueryClient();
    const key = machineChatKeys.inbox("m1", "ended");
    const other = machineChatKeys.inbox("m2", "ended");
    client.setQueryData(key, {});
    client.setQueryData(other, {});
    const { emit, unmount } = hooked(client);
    emit("agents", "updated", "m1");
    expect(client.getQueryState(key)?.isInvalidated).toBe(true);
    expect(client.getQueryState(other)?.isInvalidated).toBe(false);
    unmount();
  });

  it("sends a pulse to the pulse store only (TASK-231.1)", () => {
    const client = new QueryClient();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    renderHook(
      () => {
        useChangeEvents();
      },
      {
        wrapper: ({ children }: { children: ReactNode }) => (
          <QueryClientProvider client={client}>{children}</QueryClientProvider>
        ),
      },
    );
    const socket = FakeWebSocket.instances[0];
    if (!socket) throw new Error("no socket");
    act(() => {
      socket.emit({
        topic: "events",
        action: "ready",
        id: "",
        data: { pulses: [4, null], stall_ms: 500 },
      });
    });
    invalidate.mockClear();
    act(() => {
      socket.emit({ topic: "pulse", action: "tick", id: "", data: { ms: 9 } });
    });
    expect(invalidate).not.toHaveBeenCalled();
    expect(pulseSnapshot().values).toEqual([4, null, 9]);
  });
});
