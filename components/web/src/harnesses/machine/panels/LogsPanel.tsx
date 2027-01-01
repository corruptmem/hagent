/**
 * The log of the machine (TASK-210.24): the output of the agent and of the
 * other services, from the journal of the machine.
 *
 * - The log is text of the machine. It shows as text only, with the hidden
 *   characters as codes, and it goes to no cache.
 * - The panel follows: it reads the new lines and stays at the end. When the
 *   operator scrolls up, it stops reading. So no line moves. "Go to the newest"
 *   follows again.
 * - The machine can write more lines than the panel can read. Then the panel
 *   shows the newest ones and says so.
 */
import { memo, useEffect, useLayoutEffect, useRef, useState } from "react";
import { ApiError } from "../../../api/client";
import { machineOff } from "../../../api/machineFiles";
import {
  readMachineLog,
  type LogFilter,
  type LogLevel,
  type LogLine,
} from "../../../api/machineState";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText, visible } from "../../../components/plainText";
import { EmptyState, Loading } from "../../../components/ui";
import { formatCount } from "../../../screens/inspect/format";
import type { PanelProps } from "./registry";

/** The time between two reads. */
export const LOG_POLL_MS = 2500;
/** The time between two reads while the machine does not run, or after a
 * fault. */
export const LOG_WAIT_MS = 5000;
/** The most lines in the panel. */
export const MAX_LINES = 2000;
/** The most names in the row of the sources. */
const MAX_SOURCES = 12;
/** The end of the log, with some room for a part of a line. */
const END_PX = 24;

const LEVELS: [LogLevel, string][] = [
  ["info", "Info"],
  ["warn", "Warn"],
  ["error", "Error"],
];

const OFF: Record<string, string> = {
  missing: "The agent has no machine yet.",
  stopped: "The machine is off. Its log shows here when it runs.",
  starting: "The machine starts.",
  stopping: "The machine stops.",
  restarting: "The machine restarts.",
  error: "The machine has a fault, so its log is not readable.",
};

interface Log {
  lines: LogLine[];
  /** There are older lines that the panel does not show. */
  cut: boolean;
  /** The machine wrote faster than the panel can read. */
  skipped: boolean;
}

/** Read the log and follow it. `live` false stops the reads. */
function useLog(agentId: string, filter: LogFilter, live: boolean) {
  const { level, source } = filter;
  const [log, setLog] = useState<Log | null>(null);
  const [error, setError] = useState<unknown>(null);
  const next = useRef<string | null>(null);

  // Another filter is another log.
  const [shown, setShown] = useState({ agentId, level, source });
  if (
    shown.agentId !== agentId ||
    shown.level !== level ||
    shown.source !== source
  ) {
    setShown({ agentId, level, source });
    setLog(null);
    setError(null);
  }
  useEffect(() => {
    next.current = null;
  }, [agentId, level, source]);

  useEffect(() => {
    if (!live) return;
    const stop = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const read = async () => {
      let wait = LOG_POLL_MS;
      // A hidden page reads nothing.
      if (!document.hidden) {
        try {
          const after = next.current;
          const get = (from: string | null) =>
            readMachineLog(agentId, { level, source }, from, stop.signal);
          let page = await get(after);
          const skipped = after !== null && page.more;
          if (skipped) page = await get(null);
          if (stop.signal.aborted) return;
          const fresh = after === null || skipped;
          next.current = page.next;
          setError(null);
          if (fresh || page.lines.length > 0)
            setLog((old) => {
              const lines =
                fresh || !old ? page.lines : [...old.lines, ...page.lines];
              return {
                lines: lines.slice(-MAX_LINES),
                cut:
                  lines.length > MAX_LINES ||
                  (fresh ? page.more : (old?.cut ?? false)),
                skipped,
              };
            });
        } catch (err) {
          if (stop.signal.aborted) return;
          if (err instanceof ApiError && err.code === "place_lost") {
            next.current = null;
          } else {
            setError(err);
            wait = LOG_WAIT_MS;
          }
          // The journal goes on after a restart: the place stays good.
        }
      }
      timer = setTimeout(() => void read(), wait);
    };
    void read();
    return () => {
      stop.abort();
      clearTimeout(timer);
    };
  }, [agentId, level, source, live]);
  return { log, error };
}

export default function LogsPanel({ agentId }: PanelProps) {
  const [filter, setFilter] = useState<LogFilter>({
    level: "info",
    source: null,
  });
  const [following, setFollowing] = useState(true);
  const { log, error } = useLog(agentId, filter, following);
  // A source stays in the row when its lines go away.
  const [sources, setSources] = useState<string[]>([]);
  const fresh = new Set(
    (log?.lines ?? []).map((l) => l.source).filter((s) => !FIXED.has(s)),
  );
  const added = [...fresh].filter((s) => !sources.includes(s));
  if (added.length > 0 && sources.length < MAX_SOURCES)
    setSources([...sources, ...added].slice(0, MAX_SOURCES));

  const box = useRef<HTMLDivElement>(null);
  const toEnd = () => {
    if (box.current) box.current.scrollTop = box.current.scrollHeight;
  };
  useLayoutEffect(() => {
    if (following) toEnd();
  }, [log, following]);

  const pick = (change: Partial<LogFilter>) => {
    setFilter({ ...filter, ...change });
    setFollowing(true);
  };
  const off = machineOff(error);
  const lines = log?.lines ?? [];
  return (
    <div className="machine-log">
      <div className="machine-log-bar">
        <div role="group" aria-label="Source" className="machine-log-sources">
          {[null, "agent", "system", ...sources].map((s) => (
            <button
              key={s ?? ""}
              type="button"
              aria-pressed={filter.source === s}
              onClick={() => {
                pick({ source: s });
              }}
            >
              {s === null ? "All" : nameText(s, 40)}
            </button>
          ))}
        </div>
        <div className="segmented" role="group" aria-label="Lowest level">
          {LEVELS.map(([level, word]) => (
            <button
              key={level}
              type="button"
              aria-pressed={filter.level === level}
              onClick={() => {
                pick({ level });
              }}
            >
              {word}
            </button>
          ))}
        </div>
      </div>
      {error && off === null ? <ErrorMessage error={error} /> : null}
      {off !== null ? (
        <p className="warning-box" role="status">
          {OFF[off] ?? OFF.stopped}
        </p>
      ) : null}
      <div
        ref={box}
        className="machine-log-lines"
        role="log"
        // New lines come all the time: a screen reader must not read each one.
        aria-live="off"
        aria-label="Log"
        tabIndex={0}
        onScroll={(e) => {
          const { scrollTop, scrollHeight, clientHeight } = e.currentTarget;
          setFollowing(scrollHeight - scrollTop - clientHeight <= END_PX);
        }}
      >
        {log === null && !error ? <Loading /> : null}
        {log !== null && !error && lines.length === 0 ? (
          <EmptyState>No lines.</EmptyState>
        ) : null}
        {lines.map((line) => (
          <Line key={line.cursor} line={line} />
        ))}
      </div>
      <div className="machine-log-foot">
        <span
          className="machine-dot"
          data-tone={following && !error ? "ok" : "off"}
        />
        {!following ? (
          <button
            type="button"
            className="link"
            onClick={() => {
              setFollowing(true);
              box.current?.focus();
            }}
          >
            Paused. Go to the newest
          </button>
        ) : error ? (
          "Waiting"
        ) : (
          "Following"
        )}
        <span className="machine-log-count">
          {log?.skipped ? "Too many lines to follow. " : ""}
          {log?.cut ? "Newest " : ""}
          {formatCount(lines.length)} {lines.length === 1 ? "line" : "lines"}
        </span>
      </div>
    </div>
  );
}

const FIXED = new Set(["agent", "system"]);

const Line = memo(function Line({ line }: { line: LogLine }) {
  return (
    <div className="machine-log-line" data-level={line.level}>
      <div>
        <time dateTime={line.time} title={formatDate(line.time)}>
          {formatDate(line.time, "timeSeconds")}
        </time>
        <span className="machine-log-source">{nameText(line.source, 60)}</span>
        <span className="machine-log-level">{line.level}</span>
      </div>
      <p>
        {visible(line.text)}
        {line.cut ? (
          <span className="meta"> … (the line is longer)</span>
        ) : null}
      </p>
    </div>
  );
});
