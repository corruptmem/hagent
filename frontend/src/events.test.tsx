import {
  InfiniteQueryObserver,
  QueryClient,
  QueryClientProvider,
} from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { codeKeys } from "./api/code";
import { machineChatKeys } from "./api/machineChat";
import { useChangeEvents } from "./events";
import { pulseSnapshot } from "./pulse";
import { FakeWebSocket } from "./test/setup";

describe("change events", () => {
  it("marks the Code tab of an agent stale when its turn ends (TASK-185)", () => {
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
      socket.emit({ topic: "events", action: "ready", id: "" });
    });
    invalidate.mockClear();
    act(() => {
      socket.emit({ topic: "code_wakes", action: "turn_started", id: "a1" });
    });
    expect(invalidate).not.toHaveBeenCalledWith({
      queryKey: codeKeys.all("a1"),
    });
    act(() => {
      socket.emit({ topic: "code_wakes", action: "turn_ended", id: "a1" });
    });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: codeKeys.all("a1") });
  });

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
