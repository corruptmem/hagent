import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach, beforeEach, vi } from "vitest";
import { LAYOUT, installLayout, layout } from "./layout";
import { KINDS_KEY } from "../api/prefetch";
import { HARNESSES_KEY } from "../api/harnessStore";
import { contactBack } from "../connection";
import { settle } from "../harnesses/machine/settled";
import { resetPulse } from "../pulse";

installLayout();

// xterm.js needs a real browser: the tests use a fake terminal.
vi.mock("@xterm/xterm", () => import("./fakeXterm"));
vi.mock("@xterm/addon-fit", () => import("./fakeXterm"));

// findBy and waitFor give up after this time. The default (1 s) is too short
// while parallel test runs share the CPU. A passing check returns at once.
configure({ asyncUtilTimeout: 10_000 });

/** A WebSocket that never connects. Tests drive it with `emit`. */
export class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  readonly url: string;
  onmessage: ((event: MessageEvent<string>) => void) | null = null;
  onclose: (() => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  emit(data: unknown) {
    this.onmessage?.(
      new MessageEvent("message", { data: JSON.stringify(data) }),
    );
  }

  close() {
    this.onclose = null;
  }
}

beforeEach(() => {
  FakeWebSocket.instances = [];
  // The pulse store is one for the page (TASK-231.1).
  resetPulse();
  contactBack();
  Object.assign(layout, LAYOUT);
  // A test clicks at once. `settled.test.tsx` sets the real time.
  settle.ms = 0;
  settle.now = () => performance.now();
  vi.stubGlobal("WebSocket", FakeWebSocket);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  document.head.querySelectorAll("base").forEach((b) => {
    b.remove();
  });
  // The tests share agent IDs across kinds: forget the stored kinds.
  window.localStorage.removeItem(KINDS_KEY);
  window.localStorage.removeItem(HARNESSES_KEY);
  // The draft of the message box (TASK-263).
  for (const key of Object.keys(window.localStorage))
    if (/^hagent\.(draft|options|send)\./.test(key))
      window.localStorage.removeItem(key);
});
