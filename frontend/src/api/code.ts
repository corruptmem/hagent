import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";
import { request } from "./client";

// The read-only repository routes of a code agent (TASK-66.13.1,
// docs/api.md "Repository of a code agent"). They live in their own module,
// so the screen of a code agent does not share a file with other work.

export type CodeEntryKind = "file" | "dir" | "symlink" | "other";

/** One entry of a folder of the working tree. */
export interface CodeEntry {
  name: string;
  /** Null for a name that is not UTF-8: no route can name it. */
  path: string | null;
  kind: CodeEntryKind;
  size: number;
  /** A folder: the entries below it (at most 1000). */
  entries?: number;
  /** A symlink: the tree path of its target, or null out of the tree. */
  target?: string | null;
  outside?: boolean;
  links?: number;
}

export interface CodeFolder {
  path: string;
  entries: CodeEntry[];
  count: number;
  offset: number;
  limit: number;
  truncated: boolean;
  next_offset: number | null;
  listing_truncated: boolean;
}

/** One file of the working tree, or a symlink in the tree. */
export interface CodeFile {
  path: string;
  kind: "file" | "symlink";
  size?: number;
  content?: string;
  binary?: boolean;
  too_large?: boolean;
  target?: string;
}

export interface CodeAuthor {
  name: string;
  email: string;
}

export interface CodeCommitSummary {
  id: string;
  time: string;
  author: CodeAuthor;
  subject: string;
  message: string;
}

export interface CodeLog {
  commits: CodeCommitSummary[];
  skip: number;
  limit: number;
  next_skip: number | null;
  /** True when the page ends early: its git output reached 4 MiB. */
  truncated?: boolean;
}

/** One changed file: the git status letter (A, M, D, T) and the path. */
export interface CodeFileChange {
  status: string;
  path: string;
}

export interface CodeCommit extends CodeCommitSummary {
  parents: string[];
  files: CodeFileChange[];
  diff: string;
  truncated: boolean;
}

export interface CodeChanges {
  head: string | null;
  dirty: boolean;
  files: CodeFileChange[];
  refused: { path: string; reason: string }[];
  diff: string;
  truncated?: boolean;
  /** The number of changed files. `files` lists at most 2000. */
  file_count?: number;
  /** True above 200 changed files: `files` has the names only, no diff. */
  too_many_files?: boolean;
}

/** The last repack of the git directory (`GET .../code/storage`). */
export interface CodeRepack {
  time: string;
  head: string | null;
  before_bytes: number;
  after_bytes: number | null;
  error: string | null;
}

/**
 * The part of the push state that the footer shows (TASK-228): the error
 * of the last push of the brain branch (the run history), with no secret.
 */
export interface CodePush {
  brain_error?: string | null;
}

/** The git size of the repository and its warning (TASK-66.20). */
export interface CodeStorage {
  git_bytes: number;
  warning_bytes: number;
  warning: boolean;
  repack: CodeRepack | null;
  push?: CodePush | null;
}

const base = (id: string) => `api/agents/${encodeURIComponent(id)}/code`;

export const codeApi = {
  folder: (id: string, path: string, offset = 0) =>
    request<CodeFolder>(
      "GET",
      `${base(id)}/folder?${new URLSearchParams({ path, offset: String(offset) }).toString()}`,
    ),
  file: (id: string, path: string) =>
    request<CodeFile>(
      "GET",
      `${base(id)}/file?${new URLSearchParams({ path }).toString()}`,
    ),
  commits: (id: string, skip = 0) =>
    request<CodeLog>("GET", `${base(id)}/commits?skip=${skip}`),
  commit: (id: string, sha: string) =>
    request<CodeCommit>(
      "GET",
      `${base(id)}/commits/${encodeURIComponent(sha)}`,
    ),
  changes: (id: string) => request<CodeChanges>("GET", `${base(id)}/changes`),
  storage: (id: string) => request<CodeStorage>("GET", `${base(id)}/storage`),
};

export const codeKeys = {
  all: (id: string) => ["code", id] as const,
  folder: (id: string, path: string) => ["code", id, "folder", path] as const,
  file: (id: string, path: string) => ["code", id, "file", path] as const,
  commits: (id: string) => ["code", id, "commits"] as const,
  commit: (id: string, sha: string) => ["code", id, "commit", sha] as const,
  changes: (id: string) => ["code", id, "changes"] as const,
  storage: (id: string) => ["code", id, "storage"] as const,
};

/** The pages of one folder of the working tree. */
export const codeFolderQuery = (id: string, path: string) =>
  infiniteQueryOptions({
    queryKey: codeKeys.folder(id, path),
    queryFn: ({ pageParam }) => codeApi.folder(id, path, pageParam),
    initialPageParam: 0,
    getNextPageParam: (last: CodeFolder) => last.next_offset ?? undefined,
  });

export const codeFileQuery = (id: string, path: string) =>
  queryOptions({
    queryKey: codeKeys.file(id, path),
    queryFn: () => codeApi.file(id, path),
  });

/** The pages of the commit log, newest first. */
export const codeCommitsQuery = (id: string) =>
  infiniteQueryOptions({
    queryKey: codeKeys.commits(id),
    queryFn: ({ pageParam }) => codeApi.commits(id, pageParam),
    initialPageParam: 0,
    getNextPageParam: (last: CodeLog) => last.next_skip ?? undefined,
  });

/** A commit never changes, so its query never goes stale. */
export const codeCommitQuery = (id: string, sha: string) =>
  queryOptions({
    queryKey: codeKeys.commit(id, sha),
    queryFn: () => codeApi.commit(id, sha),
    staleTime: Infinity,
  });

export const codeStorageQuery = (id: string) =>
  queryOptions({
    queryKey: codeKeys.storage(id),
    queryFn: () => codeApi.storage(id),
  });

export const codeChangesQuery = (id: string) =>
  queryOptions({
    queryKey: codeKeys.changes(id),
    queryFn: () => codeApi.changes(id),
  });
