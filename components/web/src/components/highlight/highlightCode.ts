/** Only these fence labels start the syntax worker. */
const languages = new Map([
  ["yaml", "yaml"],
  ["yml", "yaml"],
  ["json", "json"],
  ["py", "python"],
  ["python", "python"],
  ["sh", "bash"],
  ["shell", "bash"],
  ["bash", "bash"],
  ["js", "javascript"],
  ["javascript", "javascript"],
  ["jinja", "django"],
  ["jinja2", "django"],
  ["django", "django"],
]);

export function codeLanguage(label: string): string | undefined {
  return languages.get(label.toLowerCase());
}

export type CodeTone = "comment" | "literal" | "keyword" | "name" | "template";
export type CodeRange = [start: number, end: number, tone: CodeTone];

type Receive = (ranges: CodeRange[] | null) => void;
const pending = new Map<number, Receive>();
let worker: Worker | undefined;
let requestId = 0;
let deadline: ReturnType<typeof setTimeout> | undefined;

/** Stop a stuck grammar. The code stays readable if the worker cannot finish. */
function reset() {
  worker?.terminate();
  worker = undefined;
  clearTimeout(deadline);
  for (const receive of pending.values()) receive(null);
  pending.clear();
}

function watchProgress() {
  clearTimeout(deadline);
  if (pending.size > 0) deadline = setTimeout(reset, 2500);
}

function startWorker(): Worker {
  const engine = new Worker(new URL("./syntax.worker.ts", import.meta.url), {
    type: "module",
  });
  engine.onmessage = (
    event: MessageEvent<{ id: number; ranges: CodeRange[] | null }>,
  ) => {
    const { id, ranges } = event.data;
    const receive = pending.get(id);
    pending.delete(id);
    receive?.(ranges);
    watchProgress();
  };
  engine.onerror = reset;
  engine.onmessageerror = reset;
  return engine;
}

/** One worker for the chat. An open fence never calls this function. */
export function highlightCode(
  text: string,
  language: string,
  receive: Receive,
) {
  if (typeof Worker === "undefined" || pending.size >= 128) return;
  const id = ++requestId;
  try {
    worker ??= startWorker();
    pending.set(id, receive);
    worker.postMessage({ id, text, language });
    if (pending.size === 1) watchProgress();
  } catch {
    reset();
  }
  return () => {
    // Keep tracking queued work for the timeout, but drop the component.
    if (pending.has(id)) pending.set(id, () => {});
  };
}
