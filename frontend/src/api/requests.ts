import { queryOptions } from "@tanstack/react-query";
import { request } from "./client";

// The change requests of a code agent (TASK-66.9.1, docs/api.md "Change
// requests of a code agent").

export type RequestKind = "core" | "operator" | "packages";
export type RequestStatus =
  | "pending"
  | "applying"
  | "approved"
  | "rejected"
  | "revoked"
  | "superseded"
  | "withdrawn"
  | "invalid";

/** The change of uv.lock of a package request (TASK-66.9.2). */
export interface LockDiff {
  added: { name: string; version: string }[];
  removed: { name: string; version: string }[];
  changed: { name: string; old: string; new: string }[];
}

/** One change request. */
export interface ChangeRequest {
  id: string;
  agent_id: string;
  kind: RequestKind;
  path: string;
  status: RequestStatus;
  commit: string;
  text: string;
  /** The text after an edit of the operator, or null. */
  edited: string | null;
  reason: string;
  base_version: number | null;
  result_version: number | null;
  note: string | null;
  error: string | null;
  detail: Record<string, unknown>;
  created_at: string;
  updated_at: string;
  decided_at: string | null;
  decision_commit: string | null;
}

/** One changed field of a core request. */
export interface RequestFieldChange {
  path: string;
  old: unknown;
  new: unknown;
}

/** The change that an approval makes now. */
export interface RequestPreview {
  version: number;
  changes?: RequestFieldChange[];
  old_text?: string;
  new_text?: string;
  /** The unified diff of an OPERATOR.md request, one line each. */
  diff?: string[];
  packages?: { name: string; specifier: string; reason: string }[];
  /** Why the request does not apply now. */
  error?: string;
}

export interface ChangeRequestWithPreview extends ChangeRequest {
  preview: RequestPreview | null;
}

export interface RequestList {
  requests: ChangeRequest[];
  pending: number;
}

const base = (id: string) => `api/agents/${encodeURIComponent(id)}/requests`;

export const requestsApi = {
  list: (id: string) => request<RequestList>("GET", base(id)),
  get: (id: string, requestId: string) =>
    request<ChangeRequestWithPreview>(
      "GET",
      `${base(id)}/${encodeURIComponent(requestId)}`,
    ),
  edit: (id: string, requestId: string, text: string) =>
    request<ChangeRequestWithPreview>(
      "PUT",
      `${base(id)}/${encodeURIComponent(requestId)}`,
      { text },
    ),
  approve: (
    id: string,
    requestId: string,
    baseVersion: number | null,
    note: string,
  ) =>
    request<ChangeRequest>(
      "POST",
      `${base(id)}/${encodeURIComponent(requestId)}/approve`,
      { base_version: baseVersion, note },
    ),
  revoke: (id: string, requestId: string, note: string) =>
    request<ChangeRequest>(
      "POST",
      `${base(id)}/${encodeURIComponent(requestId)}/revoke`,
      { note },
    ),
  reject: (id: string, requestId: string, note: string) =>
    request<ChangeRequest>(
      "POST",
      `${base(id)}/${encodeURIComponent(requestId)}/reject`,
      { note },
    ),
};

export const requestKeys = {
  all: (id: string) => ["requests", id] as const,
  list: (id: string) => ["requests", id, "list"] as const,
  one: (id: string, requestId: string) =>
    ["requests", id, "one", requestId] as const,
};

export const requestListQuery = (id: string) =>
  queryOptions({
    queryKey: requestKeys.list(id),
    queryFn: () => requestsApi.list(id),
  });

export const requestQuery = (id: string, requestId: string) =>
  queryOptions({
    queryKey: requestKeys.one(id, requestId),
    queryFn: () => requestsApi.get(id, requestId),
  });
