/**
 * The terminal of the machine (TASK-258): a login shell as root in the
 * running machine of the agent.
 *
 * - The panel opens one WebSocket to the management API. A binary message
 *   carries the bytes of the terminal. A text message is a JSON object: a
 *   resize from the panel, or the end or an error from the app.
 * - The terminal fits the panel. A change of the size goes to the shell.
 * - The panel closes the WebSocket when it closes. Then the app ends the
 *   shell.
 * - A phone keyboard has no Esc, Tab, Ctrl or arrow keys. A row of keys
 *   under the terminal gives them on a touch screen.
 * - xterm.js has no scroll by touch, so a swipe scrolls here.
 */
import "@xterm/xterm/css/xterm.css";
import { FitAddon } from "@xterm/addon-fit";
import { Terminal, type ITheme } from "@xterm/xterm";
import { useEffect, useRef, useState } from "react";
import { errorText, INPUT_PART, KEYS, terminalUrl } from "./terminal";
import type { PanelProps } from "./registry";

type Status =
  | { kind: "connecting" }
  | { kind: "open" }
  | { kind: "ended"; message: string }
  | { kind: "error"; message: string };

const FONT_SIZE = 13;

const THEME: ITheme = {
  background: "#0f1115",
  foreground: "#e6e6e6",
  cursor: "#e6e6e6",
  selectionBackground: "#3a4a63",
};

export default function TerminalPanel({ agentId }: PanelProps) {
  const host = useRef<HTMLDivElement>(null);
  const send = useRef<(data: string) => void>(() => undefined);
  const [status, setStatus] = useState<Status>({ kind: "connecting" });
  // A new number opens a new shell.
  const [session, setSession] = useState(0);

  useEffect(() => {
    const element = host.current;
    if (!element) return;
    setStatus({ kind: "connecting" });
    const font =
      getComputedStyle(element)
        .getPropertyValue("--hg-font-family-code")
        .trim() || "monospace";
    const term = new Terminal({
      cursorBlink: true,
      fontFamily: font,
      fontSize: FONT_SIZE,
      scrollback: 5000,
      theme: THEME,
    });
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(element);
    fitSafely(fit);
    // The web font can arrive after xterm.js measured a cell. A new value
    // makes it measure again. Else the rows do not fit the box.
    let gone = false;
    // jsdom has no font set.
    if ("fonts" in document)
      void document.fonts.load(`${String(FONT_SIZE)}px ${font}`).then(() => {
        if (gone) return;
        term.options.fontFamily = `${font}, monospace`;
        fitSafely(fit);
      });
    const stopTouch = touchScroll(element, term);

    const socket = new WebSocket(terminalUrl(agentId, term.cols, term.rows));
    socket.binaryType = "arraybuffer";
    const encoder = new TextEncoder();
    let done = false;
    const finish = (next: Status) => {
      if (done) return;
      done = true;
      setStatus(next);
    };

    // The app takes messages of at most 64 KiB: a long paste goes in parts.
    const sendBytes = (bytes: Uint8Array<ArrayBuffer>) => {
      if (socket.readyState !== WebSocket.OPEN) return;
      for (let at = 0; at < bytes.length; at += INPUT_PART)
        socket.send(bytes.subarray(at, at + INPUT_PART));
    };
    send.current = (data) => {
      sendBytes(encoder.encode(data));
      term.focus();
    };

    socket.onopen = () => {
      // The box can get its size after the URL took the first size.
      socket.send(
        JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }),
      );
      setStatus({ kind: "open" });
      term.focus();
    };
    socket.onmessage = (event: MessageEvent<ArrayBuffer | string>) => {
      if (typeof event.data !== "string") {
        term.write(new Uint8Array(event.data));
        return;
      }
      let data: { type?: unknown; code?: unknown; message?: unknown };
      try {
        data = JSON.parse(event.data) as typeof data;
      } catch {
        return;
      }
      if (data.type === "exit")
        finish({ kind: "ended", message: "The shell ended." });
      else if (data.type === "error")
        finish({ kind: "error", message: errorText(data) });
    };
    socket.onclose = () => {
      finish({ kind: "ended", message: "The connection closed." });
    };

    const input = term.onData((data) => {
      sendBytes(encoder.encode(data));
    });
    const binary = term.onBinary((data) => {
      sendBytes(Uint8Array.from(data, (c) => c.charCodeAt(0) & 0xff));
    });
    const resize = term.onResize(({ cols, rows }) => {
      if (socket.readyState === WebSocket.OPEN)
        socket.send(JSON.stringify({ type: "resize", cols, rows }));
    });
    // jsdom has no ResizeObserver.
    const observer =
      typeof ResizeObserver === "undefined"
        ? null
        : new ResizeObserver(() => {
            fitSafely(fit);
          });
    observer?.observe(element);

    return () => {
      done = true;
      gone = true;
      stopTouch();
      send.current = () => undefined;
      observer?.disconnect();
      input.dispose();
      binary.dispose();
      resize.dispose();
      socket.onopen = null;
      socket.onmessage = null;
      socket.onclose = null;
      socket.close();
      term.dispose();
    };
  }, [agentId, session]);

  const live = status.kind === "open";
  return (
    <div className="machine-terminal">
      <div className="machine-terminal-bar">
        <span
          className={`machine-terminal-state ${status.kind}`}
          role="status"
          aria-live="polite"
        >
          {status.kind === "connecting" && "Connecting…"}
          {status.kind === "open" && "Root shell in the machine"}
          {(status.kind === "ended" || status.kind === "error") &&
            status.message}
        </span>
        {(status.kind === "ended" || status.kind === "error") && (
          <button
            type="button"
            className="ghost"
            onClick={() => {
              setSession((n) => n + 1);
            }}
          >
            New shell
          </button>
        )}
      </div>
      <div
        ref={host}
        className="machine-terminal-screen"
        // Escape goes to the shell, not to the panel.
        onKeyDown={(e) => {
          if (e.key === "Escape") e.stopPropagation();
        }}
      />
      <div className="machine-terminal-keys" aria-label="Terminal keys">
        {KEYS.map((key) => (
          <button
            key={key.title}
            type="button"
            className="ghost"
            title={key.title}
            aria-label={key.title}
            disabled={!live}
            // Keep the focus (and the phone keyboard) in the terminal.
            onPointerDown={(e) => {
              e.preventDefault();
            }}
            onClick={() => {
              send.current(key.data);
            }}
          >
            {key.label}
          </button>
        ))}
      </div>
    </div>
  );
}

/** Scroll the lines of the terminal with one finger. The box has
 * `touch-action: none`, so the browser does not take the swipe. */
function touchScroll(element: HTMLElement, term: Terminal): () => void {
  let last: number | null = null;
  // The part of a line that the finger moved and no line showed yet.
  let rest = 0;
  const start = (e: TouchEvent) => {
    last = e.touches.length === 1 ? (e.touches[0]?.clientY ?? null) : null;
    rest = 0;
  };
  const move = (e: TouchEvent) => {
    const y = e.touches[0]?.clientY;
    if (last === null || y === undefined) return;
    // Else the browser makes a fling of the swipe, and the next tap only
    // stops the fling.
    e.preventDefault();
    rest += (last - y) / (element.clientHeight / term.rows);
    last = y;
    const lines = Math.trunc(rest);
    rest -= lines;
    if (lines !== 0) term.scrollLines(lines);
  };
  element.addEventListener("touchstart", start, { passive: true });
  element.addEventListener("touchmove", move, { passive: false });
  return () => {
    element.removeEventListener("touchstart", start);
    element.removeEventListener("touchmove", move);
  };
}

/** Fit the terminal to its box. A box with no size (a hidden panel) keeps
 * the old size. */
function fitSafely(fit: FitAddon) {
  try {
    fit.fit();
  } catch {
    // The box has no size yet.
  }
}
