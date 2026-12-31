/** A fake of xterm.js and its fit add-on for jsdom (TASK-258). Tests read
 * the output of a terminal in `written` and type with `type`. */

type Listener<T> = (value: T) => void;

class Emitter<T> {
  private listeners = new Set<Listener<T>>();

  readonly event = (listener: Listener<T>) => {
    this.listeners.add(listener);
    return {
      dispose: () => {
        this.listeners.delete(listener);
      },
    };
  };

  fire(value: T) {
    this.listeners.forEach((l) => {
      l(value);
    });
  }
}

export class Terminal {
  static instances: Terminal[] = [];
  cols = 80;
  rows = 24;
  written: string[] = [];
  disposed = false;
  options: { fontFamily?: string } = {};
  scrolled: number[] = [];
  private readonly data = new Emitter<string>();
  private readonly binary = new Emitter<string>();
  private readonly resized = new Emitter<{ cols: number; rows: number }>();
  readonly onData = this.data.event;
  readonly onBinary = this.binary.event;
  readonly onResize = this.resized.event;

  constructor() {
    Terminal.instances.push(this);
  }

  loadAddon() {
    // The fake fit add-on needs no terminal.
  }

  open() {
    // Nothing to draw.
  }

  focus() {
    // No focus in the fake.
  }

  scrollLines(amount: number) {
    this.scrolled.push(amount);
  }

  write(data: Uint8Array | string) {
    this.written.push(
      typeof data === "string" ? data : new TextDecoder().decode(data),
    );
  }

  /** The operator types `text`. */
  type(text: string) {
    this.data.fire(text);
  }

  /** The window gets a new size. */
  resize(cols: number, rows: number) {
    this.cols = cols;
    this.rows = rows;
    this.resized.fire({ cols, rows });
  }

  dispose() {
    this.disposed = true;
  }
}

export class FitAddon {
  fit() {
    // The fake terminal keeps its size.
  }
}
