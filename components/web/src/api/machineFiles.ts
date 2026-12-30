import { queryOptions } from "@tanstack/react-query";
import { appUrl } from "../base";
import { ApiError, request } from "./client";

// The files on the disk of a machine (TASK-210.14, docs/api.md "Files of a
// machine"). The names and the texts are from the machine: nobody checked
// them. A path is a token: the text of the path, with a percent code for each
// byte that is not text. Send it back as it is, and show the name.

export type MachineEntryType = "directory" | "file" | "link" | "special";
export type MachineTargetType = "directory" | "file" | "special";

export interface MachineDirEntry {
  name: string;
  /** The name in a path, where it is not the name itself. */
  token?: string;
  type: MachineEntryType;
  /** The kind of the target of a link, when it resolves inside the machine. */
  target_type?: MachineTargetType;
  size: number | null;
}

interface MachinePlace {
  name: string;
  path: string;
  /** The directories above, the root first. */
  parents: { name: string; path: string }[];
}

export interface MachineDirectory extends MachinePlace {
  type: "directory";
  entries: MachineDirEntry[];
  /** The directory has more entries than the answer. */
  more: boolean;
}

export interface MachineFileView extends MachinePlace {
  type: "file";
  size: number;
  modified_at: string | null;
  /** The app can send the file. */
  download: boolean;
  kind: "text" | "binary" | "large" | "special";
  /** The type as text, for example "SQLite database". */
  label: string;
  text?: string;
  lines?: number;
  shown_lines?: number;
  /** The number of the shown lines that are not whole. */
  cut_lines?: number;
}

const fsPath = (agentId: string) =>
  `api/agents/${encodeURIComponent(agentId)}/machine/fs`;

/** The path of an entry of the directory `dir`. */
export const machineEntryPath = (dir: string, entry: MachineDirEntry) =>
  `${dir === "/" ? "" : dir}/${entry.token ?? entry.name}`;

/** The app takes 8,190 bytes in the first line of a request. Above it, the
 * answer is no answer of the API. */
const MAX_URL = 8000;

/** The files of a version, or of the machine now (null). */
export type FilesVersion = string | null;

const queryOf = (path: string | null, version: FilesVersion) => {
  const parts = [
    ...(path === null ? [] : [`path=${encodeURIComponent(path)}`]),
    ...(version === null ? [] : [`version=${encodeURIComponent(version)}`]),
  ];
  return parts.length ? `?${parts.join("&")}` : "";
};

/** The address of a download. */
export const machineDownloadUrl = (
  agentId: string,
  path: string,
  version: FilesVersion = null,
) => appUrl(`${fsPath(agentId)}/download${queryOf(path, version)}`);

export type MachineOffState =
  "missing" | "stopped" | "starting" | "stopping" | "restarting" | "error";

/** The state of a machine that does not run, from the error of a read. */
export function machineOff(error: unknown): MachineOffState | null {
  if (!(error instanceof ApiError) || error.code !== "machine_not_running")
    return null;
  const { state } = (error.details ?? {}) as { state?: MachineOffState };
  return state ?? "stopped";
}

/** How often the panel asks again while the machine does not run. */
export const OFF_POLL_MS = 5000;

export type MachineView = MachineDirectory | MachineFileView;

/** Read one path of the machine; null is the first directory. */
export async function readMachinePath(
  agentId: string,
  path: string | null,
  version: FilesVersion,
  signal?: AbortSignal,
): Promise<MachineView> {
  // The address of the download is the longer one.
  const url = machineDownloadUrl(agentId, path ?? "", version);
  if (url.pathname.length + url.search.length > MAX_URL)
    throw new ApiError(414, "path_too_long", "the path is too long");
  return request<MachineView>(
    "GET",
    `${fsPath(agentId)}${queryOf(path, version)}`,
    undefined,
    signal,
  );
}

export const machineStartKey = (agentId: string, version: FilesVersion) =>
  ["machine-fs", agentId, version] as const;

/**
 * The first directory. It asks again while the machine does not run, and
 * never after the first answer: only the operator reads a path again. The
 * key is not below the chat of the agent, so a chat event reloads nothing.
 */
export const machineStartQuery = (agentId: string, version: FilesVersion) =>
  queryOptions({
    queryKey: machineStartKey(agentId, version),
    queryFn: ({ signal }) => readMachinePath(agentId, null, version, signal),
    enabled: (query) => query.state.data === undefined,
    gcTime: 0,
    retry: false,
    refetchInterval: (query) =>
      machineOff(query.state.error) === null ? false : OFF_POLL_MS,
  });
