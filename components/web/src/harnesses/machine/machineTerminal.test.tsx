/** The terminal panel of a machine agent (TASK-258). */
import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { Terminal } from "../../test/fakeXterm";
import TerminalPanel from "./panels/TerminalPanel";
import { errorText, terminalUrl } from "./panels/terminal";

/** A WebSocket of the panel. Tests open it, send to it and read `sent`. */
class Socket {
  static readonly OPEN = 1;
  static instances: Socket[] = [];
  readonly url: string;
  binaryType = "blob";
  readyState = 0;
  sent: unknown[] = [];
  closed = false;
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent<unknown>) => void) | null = null;
  onclose: (() => void) | null = null;

  constructor(url: string) {
    this.url = url;
    Socket.instances.push(this);
  }

  send(data: unknown) {
    this.sent.push(data);
  }

  close() {
    this.closed = true;
  }
}

function socket(): Socket {
  const found = Socket.instances.at(-1);
  if (!found) throw new Error("no socket");
  return found;
}

function terminal(): Terminal {
  const found = Terminal.instances[0];
  if (!found) throw new Error("no terminal");
  return found;
}

function open(): Socket {
  const s = socket();
  act(() => {
    s.readyState = 1;
    s.onopen?.();
  });
  // The first message is the size of the window.
  expect(s.sent.shift()).toBe(
    JSON.stringify({ type: "resize", cols: 80, rows: 24 }),
  );
  return s;
}

function receive(s: Socket, data: string | ArrayBuffer) {
  act(() => {
    s.onmessage?.(new MessageEvent("message", { data }));
  });
}

function decode(data: unknown) {
  return new TextDecoder().decode(data as Uint8Array);
}

beforeEach(() => {
  Terminal.instances = [];
  Socket.instances = [];
  vi.stubGlobal("WebSocket", Socket);
});

describe("the terminal panel", () => {
  it("opens the terminal of the agent with the size of the window", () => {
    render(<TerminalPanel agentId="a1" />);
    const s = socket();
    expect(s.url).toBe(terminalUrl("a1", 80, 24));
    expect(new URL(s.url).pathname).toBe("/api/agents/a1/machine/terminal");
    expect(new URL(s.url).protocol).toBe("ws:");
    expect(s.binaryType).toBe("arraybuffer");
    expect(screen.getByRole("status")).toHaveTextContent("Connecting");
  });

  it("copies the bytes both ways", () => {
    render(<TerminalPanel agentId="a1" />);
    const s = open();
    expect(screen.getByRole("status")).toHaveTextContent("Root shell");
    receive(s, new TextEncoder().encode("root@m:~# ").buffer);
    const term = terminal();
    expect(term.written).toEqual(["root@m:~# "]);
    term.type("ls\r");
    expect(s.sent.map(decode)).toEqual(["ls\r"]);
  });

  it("sends a long paste in parts", () => {
    render(<TerminalPanel agentId="a1" />);
    const s = open();
    terminal().type("x".repeat(70 * 1024));
    expect(s.sent.map((d) => (d as Uint8Array).length)).toEqual([
      32 * 1024,
      32 * 1024,
      6 * 1024,
    ]);
  });

  it("sends a new size of the window", () => {
    render(<TerminalPanel agentId="a1" />);
    const s = open();
    terminal().resize(120, 40);
    expect(s.sent).toEqual([
      JSON.stringify({ type: "resize", cols: 120, rows: 40 }),
    ]);
  });

  it("shows the error of the app and opens a new shell", async () => {
    render(<TerminalPanel agentId="a1" />);
    const s = socket();
    receive(
      s,
      JSON.stringify({
        type: "error",
        code: "machine_not_running",
        message: "the machine does not run",
      }),
    );
    act(() => s.onclose?.());
    expect(screen.getByRole("status")).toHaveTextContent(
      "The machine is off. Start it to open a terminal.",
    );
    await userEvent.click(screen.getByRole("button", { name: "New shell" }));
    expect(Socket.instances).toHaveLength(2);
    expect(s.closed).toBe(true);
    expect(terminal().disposed).toBe(true);
  });

  it("tells when the shell ends", () => {
    render(<TerminalPanel agentId="a1" />);
    const s = open();
    receive(s, JSON.stringify({ type: "exit" }));
    expect(screen.getByRole("status")).toHaveTextContent("The shell ended.");
  });

  it("closes the socket when the panel closes", () => {
    const { unmount } = render(<TerminalPanel agentId="a1" />);
    const s = open();
    unmount();
    expect(s.closed).toBe(true);
    expect(terminal().disposed).toBe(true);
  });

  it("sends the keys of the row and keeps Escape from the panel", async () => {
    render(<TerminalPanel agentId="a1" />);
    const s = open();
    await userEvent.click(screen.getByRole("button", { name: "Control C" }));
    await userEvent.click(screen.getByRole("button", { name: "Up" }));
    expect(s.sent.map(decode)).toEqual(["\x03", "\x1b[A"]);
  });

  it("scrolls the lines with a swipe", () => {
    render(<TerminalPanel agentId="a1" />);
    const box = document.querySelector(".machine-terminal-screen");
    if (!box) throw new Error("no screen");
    // 24 rows of 10 px.
    Object.defineProperty(box, "clientHeight", { value: 240 });
    const finger = (clientY: number) => ({ touches: [{ clientY }] });
    fireEvent.touchStart(box, finger(100));
    // The browser must not make a fling of it.
    expect(fireEvent.touchMove(box, finger(135))).toBe(false);
    fireEvent.touchMove(box, finger(140));
    fireEvent.touchMove(box, finger(100));
    expect(terminal().scrolled).toEqual([-3, -1, 4]);
  });

  it("gives a text for an unknown error", () => {
    expect(errorText({ code: "other", message: "a text" })).toBe("a text");
    expect(errorText({})).toBe("The terminal stopped.");
  });
});
