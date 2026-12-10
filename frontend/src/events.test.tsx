import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { codeKeys } from "./api/code";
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
