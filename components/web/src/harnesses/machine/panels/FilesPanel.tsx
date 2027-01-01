/**
 * The files on the disk of the machine (TASK-210.14). The panel only reads.
 *
 * - The operator can choose a version of the machine (TASK-293.18). Its files
 *   show also when the machine is off.
 * - The machine is not trusted. Its names and texts show as text, with the
 *   hidden characters as codes. A path goes back to the app as the app gave
 *   it. The app follows a link inside the machine and gives the real place.
 * - Nothing here changes by itself: the operator picks, or reads again.
 * - The content stays in this panel. It goes to no cache.
 * - A directory can have 2,000 rows. So the list is one tab stop, and the
 *   arrow keys move in it.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  memo,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent,
} from "react";
import { ApiError } from "../../../api/client";
import {
  machineDownloadUrl,
  machineEntryPath,
  machineOff,
  machineStartKey,
  machineStartQuery,
  readMachinePath,
  type MachineDirectory,
  type MachineDirEntry,
  type MachineFileView,
  type MachineOffState,
  type FilesVersion,
  type MachineView,
} from "../../../api/machineFiles";
import {
  machineVersionsQuery,
  VERSION_REASON,
  type MachineVersion,
} from "../../../api/machineVersions";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { formatBytes } from "../../../components/format";
import { nameText, visible } from "../../../components/plainText";
import { EmptyState, Icon, Loading } from "../../../components/ui";
import { formatCount } from "../../../screens/inspect/format";
import { PathIcon } from "../PathIcon";
import type { PanelProps } from "./registry";

const OFF: Record<MachineOffState, string> = {
  missing: "The agent has no machine yet. It gets one when you turn it on.",
  stopped: "The machine is off. Turn the agent on to see its files.",
  starting: "The machine starts. Its files show here when it runs.",
  stopping: "The machine stops.",
  restarting: "The machine restarts. Its files show here when it runs.",
  error: "The machine has a fault, so its files are not readable.",
};

/** The errors that need other words than the text of the app. */
const ERRORS: Record<string, string> = {
  not_found: "This is not there any more.",
  no_access: "The machine does not let the app read this.",
  kernel_files: "These are files of the kernel. The app does not read them.",
  timeout: "The machine did not answer in time.",
  busy: "Too many reads run now. Try again in some seconds.",
  path_too_long: "This path is too long for the app.",
};

const FOLDER =
  "M3 6.5A1.5 1.5 0 0 1 4.5 5H9l2 2h8.5A1.5 1.5 0 0 1 21 8.5v9a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 17.5z";
const FILE = "M6 3h8l5 5v13H6zM14 3v5h5";
const LINK = "M10 14L20 4M13 4h7v7M18 14v5H5V6h5";
const DISK =
  "M5 6c0-1.4 3.1-2.5 7-2.5s7 1.1 7 2.5-3.1 2.5-7 2.5S5 7.4 5 6zM5 6v12c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5V6M5 12c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5";
const DOWNLOAD = "M12 4v11M7 10l5 5 5-5M5 20h14";

const count = (n: number, one: string, many: string) =>
  `${formatCount(n)} ${n === 1 ? one : many}`;

/** What the operator asked for: a path, or the same paths again. */
interface Ask {
  path: string;
  again?: boolean;
  /** Read this file again too. */
  file?: string;
}

const versionText = ({ time, reason, label }: MachineVersion) =>
  [
    formatDate(time),
    VERSION_REASON[reason],
    ...(label ? [visible(label)] : []),
  ].join(" · ");

export default function FilesPanel({ agentId }: PanelProps) {
  const { data } = useQuery(machineVersionsQuery(agentId));
  const [chosen, setChosen] = useState<FilesVersion>(null);
  const versions = data?.versions ?? [];
  // A version can go away while the panel is open.
  const version = versions.some((v) => v.id === chosen) ? chosen : null;
  return (
    <>
      {versions.length ? (
        <label className="machine-fs-version">
          Files of
          <select
            value={version ?? ""}
            onChange={(e) => {
              setChosen(e.target.value || null);
            }}
          >
            <option value="">The machine now</option>
            {versions.map((v) => (
              <option key={v.id} value={v.id}>
                {versionText(v)}
              </option>
            ))}
          </select>
        </label>
      ) : null}
      {/* Each version is a place of its own: no path and no file stays. */}
      <Files key={version ?? ""} agentId={agentId} version={version} />
    </>
  );
}

function Files({ agentId, version }: PanelProps & { version: FilesVersion }) {
  const client = useQueryClient();
  const start = useQuery(machineStartQuery(agentId, version));
  const [moved, setMoved] = useState<MachineDirectory | null>(null);
  const [file, setFile] = useState<MachineFileView | null>(null);
  // The row of the file: a link has another path than its file.
  const [picked, setPicked] = useState<string | null>(null);
  // The number makes each answer new for a screen reader, also when its text
  // is the same.
  const [said, setSaid] = useState({ n: 0, text: "" });
  // The row with the tab stop.
  const [stop, setStop] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const focus = useRef({ inside: false, moved: false });
  const reading = useRef<AbortController | null>(null);
  useEffect(() => () => reading.current?.abort(), []);
  // The element with the focus can go away: the row of the press, a button next
  // to an error, or the whole list when the machine stops. The browser then
  // gives the focus to the page.
  useEffect(() => {
    const { inside, moved } = focus.current;
    focus.current.moved = false;
    if (moved || (inside && document.activeElement === document.body))
      (list.current ?? box.current)?.focus();
  });

  const open = useMutation({
    mutationFn: async ({ path, file: again }: Ask) => {
      reading.current?.abort();
      const { signal } = (reading.current = new AbortController());
      const view = await readMachinePath(agentId, path, version, signal);
      const fresh =
        again === undefined
          ? null
          : await readMachinePath(agentId, again, version, signal);
      return [view, fresh] as const;
    },
    // The content does not stay in the memory of the page.
    gcTime: 0,
  });
  // The callbacks of `mutate` run for the last call only.
  const go = (ask: Ask) => {
    open.mutate(ask, {
      onSuccess: ([view, fresh]) => {
        show(view, ask);
        if (fresh?.type === "file") setFile(fresh);
      },
      onError: (error) => {
        if (machineOff(error) === null) return;
        setMoved(null);
        setFile(null);
        void client.resetQueries({
          queryKey: machineStartKey(agentId, version),
        });
      },
    });
  };
  const show = (view: MachineView, ask: Ask) => {
    const say = (text: string) => {
      setSaid(({ n }) => ({
        n: n + 1,
        text: `${ask.again ? "Read again: " : ""}${nameText(view.name)}, ${text}`,
      }));
    };
    if (view.type === "file") {
      setFile(view);
      setPicked(ask.path);
      say(factsOf(view));
      return;
    }
    setMoved(view);
    say(count(view.entries.length, "entry", "entries"));
    if (view.path === dir?.path) return;
    setStop(0);
    focus.current.moved = true;
  };

  const first = start.data?.type === "directory" ? start.data : null;
  const dir = moved ?? first;
  const off = machineOff(start.error);
  const above = dir?.parents.at(-1);
  const rows = dir
    ? [
        ...(above ? [{ entry: UP, path: above.path }] : []),
        ...dir.entries.map((entry) => ({
          entry,
          path: machineEntryPath(dir.path, entry),
        })),
      ]
    : [];
  const tabStop = Math.min(stop, rows.length - 1);
  const onKey = (e: KeyboardEvent<HTMLUListElement>) => {
    const to = {
      // The list itself can have the focus. An arrow then goes to a row.
      ArrowDown: e.target === e.currentTarget ? tabStop : tabStop + 1,
      ArrowUp: tabStop - 1,
      Home: 0,
      End: rows.length - 1,
    }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    const next = Math.max(0, Math.min(to, rows.length - 1));
    setStop(next);
    [...e.currentTarget.querySelectorAll("button")][next]?.focus();
  };
  const onPress = (e: MouseEvent<HTMLUListElement>) => {
    const button = (e.target as Element).closest("button");
    const at = [...e.currentTarget.querySelectorAll("button")].findIndex(
      (b) => b === button,
    );
    const row = rows[at];
    if (!row) return;
    setStop(at);
    go({ path: row.path });
  };
  return (
    <div
      ref={box}
      tabIndex={-1}
      className="machine-fs"
      aria-busy={open.isPending || start.isFetching}
      onFocus={() => {
        focus.current.inside = true;
      }}
      onBlur={() => {
        focus.current.inside = false;
      }}
    >
      <p className="visually-hidden" role="status">
        {off ? OFF[off] : <span key={said.n}>{said.text}</span>}
      </p>
      {off ? (
        <p className="warning-box">{OFF[off]}</p>
      ) : dir ? (
        <>
          <div className="machine-fs-path">
            <nav aria-label="Path">
              {[...dir.parents, { name: dir.name, path: dir.path }].map(
                (p, i, all) => (
                  <span key={p.path}>
                    {i > 1 ? <span aria-hidden="true">/</span> : null}
                    <button
                      type="button"
                      className="link"
                      aria-label={i === 0 ? "Root directory" : undefined}
                      aria-current={i === all.length - 1 ? "page" : undefined}
                      onClick={() => {
                        go({ path: p.path });
                      }}
                    >
                      {i === 0 ? "/" : nameText(p.name)}
                    </button>
                  </span>
                ),
              )}
            </nav>
            <button
              type="button"
              className="ghost icon-only"
              aria-label="Read again"
              title="Read again"
              onClick={() => {
                go({
                  path: dir.path,
                  again: true,
                  ...(file ? { file: file.path } : {}),
                });
              }}
            >
              <Icon name="refresh" size={14} />
            </button>
          </div>
          <Failure error={open.error} />
          <ul
            ref={list}
            tabIndex={-1}
            aria-label="Directory"
            onKeyDown={onKey}
            onClick={onPress}
          >
            {rows.map(({ entry, path }, i) => (
              <Row
                key={path}
                entry={entry}
                picked={file !== null && entry !== UP && path === picked}
                stop={i === tabStop}
              />
            ))}
          </ul>
          {dir.more ? (
            <p className="machine-fs-note">
              Only {formatCount(dir.entries.length)} entries show. The directory
              has more.
            </p>
          ) : null}
          {dir.entries.length === 0 ? (
            <EmptyState>The directory is empty.</EmptyState>
          ) : null}
          {file ? (
            <File agentId={agentId} file={file} version={version} />
          ) : dir.entries.length > 0 ? (
            <p className="machine-fs-none">Choose a file to see it.</p>
          ) : null}
        </>
      ) : start.error ? (
        <>
          <Failure error={open.error ?? start.error} />
          <div className="machine-fs-again">
            <button
              type="button"
              disabled={start.isFetching || open.isPending}
              onClick={() => {
                open.reset();
                void start.refetch();
              }}
            >
              Read again
            </button>
            <button
              type="button"
              disabled={start.isFetching || open.isPending}
              onClick={() => {
                go({ path: "/" });
              }}
            >
              Open the root directory
            </button>
          </div>
        </>
      ) : (
        <Loading />
      )}
    </div>
  );
}

function Failure({ error }: { error: unknown }) {
  // The off state has its own place.
  if (!error || machineOff(error) !== null) return null;
  const text = error instanceof ApiError ? ERRORS[error.code] : undefined;
  return text ? (
    <p className="error-box" role="alert">
      {text}
    </p>
  ) : (
    <ErrorMessage error={error} />
  );
}

/** The row of the directory above. */
const UP: MachineDirEntry = { name: "..", type: "directory", size: null };

const TYPES: Partial<Record<MachineDirEntry["type"], string>> = {
  directory: "directory",
  link: "link",
  special: "no file",
};

const TARGET_TYPES: Record<
  NonNullable<MachineDirEntry["target_type"]>,
  string
> = {
  directory: "link to directory",
  file: "link to file",
  special: "link to special file",
};

/** The list has the handlers: so a step of an arrow key renders 2 rows, not
 * each row of the list. */
const Row = memo(function Row({
  entry,
  picked,
  stop,
}: {
  entry: MachineDirEntry;
  picked: boolean;
  stop: boolean;
}) {
  const { type, target_type: targetType } = entry;
  const isLink = type === "link";
  const shown = isLink ? (targetType ?? "link") : type;
  const label = isLink && targetType ? TARGET_TYPES[targetType] : TYPES[type];
  return (
    <li>
      <button
        type="button"
        className="ghost machine-fs-row"
        data-type={shown}
        data-link={isLink ? "true" : undefined}
        tabIndex={stop ? 0 : -1}
        aria-current={picked ? "true" : undefined}
      >
        <PathIcon
          path={shown === "directory" ? FOLDER : shown === "link" ? LINK : FILE}
          size={15}
        />
        <span className="machine-fs-name">{nameText(entry.name)}</span>
        {isLink && targetType ? (
          <span className="machine-fs-link" aria-hidden="true">
            <PathIcon path={LINK} size={12} />
          </span>
        ) : null}
        {label ? <span className="visually-hidden">, {label}</span> : null}
        {entry.size === null ? null : (
          <span className="machine-fs-size">{formatBytes(entry.size)}</span>
        )}
      </button>
    </li>
  );
});

function factsOf(file: MachineFileView): string {
  if (file.kind === "special") return file.label.toLowerCase();
  const size = formatBytes(file.size);
  return file.kind === "text"
    ? `${size} · ${count(file.lines ?? 0, "line", "lines")}`
    : `${size} · ${file.kind === "large" ? "text" : "binary"}`;
}

/** Why the content does not show. */
function noteOf(file: MachineFileView): string {
  if (file.kind === "special")
    return `${file.label}. The app does not read it, because it is no file with content.`;
  const what = `${file.label}, ${formatBytes(file.size)}.`;
  const why =
    file.kind === "large"
      ? "It is too large to show here."
      : "Binary files are not shown here.";
  return `${what} ${why} ${
    file.download
      ? "Download it."
      : file.size === 0
        ? "It gives no size, so the app cannot send it."
        : "It is also too large for a download."
  }`;
}

/** What of the text does not show, or null. */
function cutOf(file: MachineFileView, shown: number): string | null {
  const less = (file.shown_lines ?? shown) < (file.lines ?? 0);
  const cut = (file.cut_lines ?? 0) > 0;
  if (!less && !cut) return null;
  const first = `Only the first ${formatCount(shown)} lines show`;
  const what = !less
    ? "Long lines are cut."
    : cut
      ? `${first}, and long lines are cut.`
      : `${first}.`;
  return file.download
    ? `${what} Download the file for all of it.`
    : `${what} The app cannot send the whole file.`;
}

function File({
  agentId,
  file,
  version,
}: {
  agentId: string;
  file: MachineFileView;
  version: FilesVersion;
}) {
  const name = nameText(file.name);
  const lines = file.text === undefined ? [] : file.text.split("\n");
  const cut = cutOf(file, lines.length);
  return (
    <section className="machine-fs-file" aria-label={name}>
      <header>
        <strong>{name}</strong>
        <span className="meta">{factsOf(file)}</span>
        {file.download ? (
          <a
            href={machineDownloadUrl(agentId, file.path, version).toString()}
            download
            aria-label={`Download ${name}`}
            title="Download"
          >
            <PathIcon path={DOWNLOAD} size={14} />
          </a>
        ) : null}
      </header>
      {file.kind !== "text" ? (
        <div className="machine-fs-binary">
          <PathIcon path={DISK} size={30} />
          <p>{noteOf(file)}</p>
        </div>
      ) : file.size === 0 ? (
        <p className="machine-fs-none">The file is empty.</p>
      ) : (
        <>
          {/* A keyboard user scrolls the box with the arrow keys. */}
          <div
            className="machine-fs-text"
            role="region"
            aria-label="File content"
            tabIndex={0}
          >
            <ol>
              {lines.map((line, i) => (
                <li key={i}>
                  <span aria-hidden="true">{i + 1}</span>
                  <code>{visible(line) || " "}</code>
                </li>
              ))}
            </ol>
          </div>
          {cut ? <p className="machine-fs-note">{cut}</p> : null}
        </>
      )}
    </section>
  );
}
