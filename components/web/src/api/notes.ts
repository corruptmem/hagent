import { infiniteQueryOptions } from "@tanstack/react-query";
import { request } from "./client";

/**
 * The notes of entities and devices that an agent changed (TASK-291,
 * docs/api.md "Notes that the agent changed"). A person can put the text
 * before a change back.
 */
export interface NoteChange {
  id: number;
  at: string;
  /** An entity ID or a device ID. */
  target: string;
  kind: "entity" | "device";
  /** An empty text is no note. */
  before: string;
  after: string;
  by: "agent" | "person";
  user_name: string | null;
  /** ok, error or pending. */
  status: string;
  error: string | null;
  /** Why the app cannot put the old text back now, or null. */
  problem: string | null;
  /** What HA has now, or null with a problem. */
  now: { text: string; version: string } | null;
}

interface NoteChanges {
  items: NoteChange[];
  next_before: number | null;
}

const path = (agentId: string) =>
  `api/agents/${encodeURIComponent(agentId)}/notes/changes`;

export const noteKeys = (agentId: string) => ["note-changes", agentId] as const;

export const noteChangesQuery = (agentId: string) =>
  infiniteQueryOptions({
    queryKey: noteKeys(agentId),
    queryFn: ({ pageParam }) =>
      request<NoteChanges>(
        "GET",
        pageParam === null
          ? path(agentId)
          : `${path(agentId)}?before=${String(pageParam)}`,
      ),
    initialPageParam: null as number | null,
    getNextPageParam: (page) => page.next_before,
  });

/** Put the text before the change back. `seen` names the text of now that the
 * person saw: the app refuses when it changed. */
export const restoreNote = (agentId: string, change: number, seen: string) =>
  request<unknown>("POST", `${path(agentId)}/${String(change)}/restore`, {
    seen,
  });
