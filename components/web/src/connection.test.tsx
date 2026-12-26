/** TASK-267.3: the page says when it has no contact with the app. */
import { act, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { lostContact } from "./connection";
import { SILENT_MS } from "./events";
import { fakeApi } from "./test/fakeApi";
import { renderApp } from "./test/render";
import { FakeWebSocket } from "./test/setup";
import * as version from "./version";

const last = () => {
  const socket = FakeWebSocket.instances.at(-1);
  if (!socket) throw new Error("no socket");
  return socket;
};
const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
const ready = () => {
  act(() => {
    last().emit({ topic: "events", action: "ready", id: "" });
  });
};
const pulse = () => {
  act(() => {
    last().emit({ topic: "pulse", action: "tick", id: "", data: { ms: 1 } });
  });
};
const bar = () => screen.queryByText(/^No connection to hagent/);

describe("the connection bar", () => {
  const check = vi.spyOn(version, "checkVersion");

  beforeEach(() => {
    vi.useFakeTimers();
    check.mockReset().mockResolvedValue();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  async function start() {
    const api = fakeApi();
    renderApp("/agents");
    await wait(100);
    ready();
    pulse();
    await wait(100);
    return api;
  }

  it("shows until the app says ready, and then loads the data again", async () => {
    const api = await start();
    act(() => {
      last().onclose?.();
    });
    // A short reconnect shows nothing.
    await wait(1000);
    expect(bar()).toBeNull();
    await wait(1000);
    expect(bar()).toBeVisible();
    // The next attempts fail too: the bar stays, with the same time.
    const text = bar()?.textContent;
    act(() => {
      last().onclose?.();
    });
    await wait(3000);
    expect(bar()?.textContent).toBe(text);
    api.calls.length = 0;
    expect(check).not.toHaveBeenCalled();
    ready();
    await wait(100);
    expect(bar()).toBeNull();
    expect(api.calls.some((c) => c.path === "/api/agents")).toBe(true);
    expect(check).toHaveBeenCalledTimes(1);
  });

  it("finds a dead socket that never closes", async () => {
    await start();
    const sockets = FakeWebSocket.instances.length;
    for (let n = 0; n < 20; n += 1) {
      await wait(1000);
      pulse();
    }
    expect(FakeWebSocket.instances).toHaveLength(sockets);
    await wait(SILENT_MS + 7000);
    expect(FakeWebSocket.instances.length).toBeGreaterThan(sockets);
    expect(bar()).toBeVisible();
  });

  it("gives up a socket that does not open, also on a hidden page (TASK-273)", async () => {
    await start();
    const hidden = vi
      .spyOn(document, "visibilityState", "get")
      .mockReturnValue("hidden");
    // A socket that opened stays: a hidden page gets no exact pulse.
    let sockets = FakeWebSocket.instances.length;
    await wait(SILENT_MS + 7000);
    expect(FakeWebSocket.instances).toHaveLength(sockets);
    act(() => {
      last().onclose?.();
    });
    await wait(1000);
    sockets = FakeWebSocket.instances.length;
    const stuck = last();
    const close = vi.spyOn(stuck, "close");
    await wait(SILENT_MS + 7000);
    expect(close).toHaveBeenCalled();
    expect(FakeWebSocket.instances).toHaveLength(sockets + 1);
    ready();
    expect(lostContact()).toBeNull();
    hidden.mockRestore();
  });

  it("connects at once when the phone shows the page or has a network", async () => {
    await start();
    for (const wake of [
      () => document.dispatchEvent(new Event("visibilitychange")),
      () => window.dispatchEvent(new Event("online")),
    ]) {
      act(() => {
        last().onclose?.();
      });
      const sockets = FakeWebSocket.instances.length;
      act(() => {
        wake();
      });
      expect(FakeWebSocket.instances).toHaveLength(sockets + 1);
      ready();
      pulse();
    }
    // A socket that works stays.
    const sockets = FakeWebSocket.instances.length;
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(FakeWebSocket.instances).toHaveLength(sockets);
    expect(lostContact()).toBeNull();
    // The network is gone: the page tests the socket now.
    act(() => {
      window.dispatchEvent(new Event("offline"));
    });
    expect(FakeWebSocket.instances).toHaveLength(sockets + 1);
    await wait(2000);
    expect(bar()).toBeVisible();
  });
});
