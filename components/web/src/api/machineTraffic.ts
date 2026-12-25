import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";
import { request } from "./client";

// The messages between two agents (TASK-268.1; docs/api.md "Messages between
// agents"). Each text is text of an agent: nobody checked it.

export interface TrafficPeer {
  agent_id: string;
  /** Null for an agent that the app does not know. */
  name: string | null;
  deleted: boolean;
}

export interface TrafficThread extends TrafficPeer {
  last_at: string;
  /** The messages of the two agents. */
  count: number;
  /** The calls to an api port of the other agent (TASK-268.4). */
  api_count: number;
}

export interface TextPart {
  text: string;
}

/** A part with no text: the app keeps its name, type and size. */
export interface OtherPart {
  kind: "file" | "link" | "data" | "other";
  name: string | null;
  type: string | null;
  size: number | null;
}

/** One side of an exchange. */
export interface TrafficBody {
  /** The ID of the raw body, or null when the app has none. */
  id: number | null;
  content_type: string | null;
  /** The bytes of the whole body, also when the record is cut. */
  size: number;
  cut: boolean;
  /** The answer broke off before its end. */
  ended_early: boolean;
  /** The raw text can be read. */
  raw: boolean;
  /** False: the app found no A2A message in the body, so `parts` is empty. */
  parsed: boolean;
  parts: (TextPart | OtherPart)[];
  task_id: string | null;
  /** The state of the A2A task, for example "TASK_STATE_COMPLETED". */
  state: string | null;
  error: string | null;
}

/** The reads of one path: one row counts them, with the last answer. */
export interface TrafficRead {
  id: number;
  at: string;
  count: number;
  method: string;
  path: string;
  status: number;
  code: string | null;
  answer: TrafficBody | null;
}

/** A call to an `api` port (TASK-268.4). */
export interface ApiCall {
  port: string;
  method: string;
  path: string;
  query: string | null;
  /** Null while the call is open. */
  duration_ms: number | null;
}

export interface TrafficItem {
  ref: string;
  at: string;
  /** "out": the agent of the page sent it. */
  direction: "in" | "out";
  delivery: "port" | "inbox" | null;
  state: "ok" | "pending" | "failed";
  status: number | null;
  code: string | null;
  /** Null for a call from before the record. */
  request: TrafficBody | null;
  answer: TrafficBody | null;
  /** The last read of the task that the answer named. */
  read: TrafficRead | null;
  /** Not null: the item is an API call, and its bodies have no parts. */
  api: ApiCall | null;
}

export interface TrafficPage {
  peer: TrafficPeer;
  /** The newest message first. */
  items: TrafficItem[];
  next_cursor: string | null;
  reads: (TrafficRead & { direction: "in" | "out" })[];
}

export interface TrafficRaw {
  body: string | null;
  cut: boolean;
}

const base = (agentId: string) =>
  `api/agents/${encodeURIComponent(agentId)}/machine/traffic`;
const REFRESH_MS = 10_000;

export const trafficThreadsQuery = (agentId: string) =>
  queryOptions({
    queryKey: ["machine-traffic", agentId] as const,
    queryFn: ({ signal }) =>
      request<{ items: TrafficThread[] }>(
        "GET",
        base(agentId),
        undefined,
        signal,
      ),
    refetchInterval: REFRESH_MS,
  });

export const trafficThreadQuery = (agentId: string, peerId: string) =>
  infiniteQueryOptions({
    queryKey: ["machine-traffic", agentId, peerId] as const,
    queryFn: ({ pageParam, signal }) =>
      request<TrafficPage>(
        "GET",
        `${base(agentId)}/${encodeURIComponent(peerId)}${
          pageParam ? `?before=${encodeURIComponent(pageParam)}` : ""
        }`,
        undefined,
        signal,
      ),
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: REFRESH_MS,
  });

export const trafficRawQuery = (agentId: string, peerId: string, id: number) =>
  queryOptions({
    queryKey: ["machine-traffic", agentId, peerId, "raw", id] as const,
    queryFn: ({ signal }) =>
      request<TrafficRaw>(
        "GET",
        `${base(agentId)}/${encodeURIComponent(peerId)}/bodies/${String(id)}`,
        undefined,
        signal,
      ),
  });
