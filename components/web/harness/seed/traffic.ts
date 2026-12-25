// The messages and the API calls between two agents (TASK-268.4). All data is
// synthetic.
import type {
  ApiCall,
  TrafficBody,
  TrafficItem,
  TrafficPage,
  TrafficThread,
} from "../../src/api/machineTraffic";
import { HOUR, MINUTE, ago, hexId } from "./util";

const PEER = {
  agent_id: hexId(0xa001, 3),
  name: "Hot water",
  deleted: false,
};

const RAW: Record<number, string> = {
  1: '{"message": {"role": "ROLE_USER", "parts": [{"text": "Is the tank hot?"}]}}',
  2: '{"message": {"role": "ROLE_AGENT", "parts": [{"text": "The tank is at 52 °C."}]}}',
  3: '{"since": "2026-11-29T12:00:00Z", "step": "1h"}',
  4: '{"unit": "°C", "values": [48.1, 49.5, 51.0, 52.2, 51.8, 50.9]}',
  5: '{"error": "no tank has the name spare"}',
};

const body = (id: number, change: Partial<TrafficBody> = {}): TrafficBody => ({
  id,
  content_type: "application/json",
  size: RAW[id]?.length ?? 0,
  cut: false,
  ended_early: false,
  raw: true,
  parsed: false,
  parts: [],
  task_id: null,
  state: null,
  error: null,
  ...change,
});

const item = (
  ref: string,
  minutes: number,
  change: Partial<TrafficItem>,
): TrafficItem => ({
  ref,
  at: ago(minutes * MINUTE),
  direction: "out",
  delivery: "port",
  state: "ok",
  status: 200,
  code: null,
  request: null,
  answer: null,
  read: null,
  api: null,
  ...change,
});

const call = (change: Partial<ApiCall>): ApiCall => ({
  port: "data",
  method: "GET",
  path: "/tanks",
  query: null,
  duration_ms: 24,
  ...change,
});

const ITEMS: TrafficItem[] = [
  item("api:5", 1, {
    status: null,
    state: "pending",
    api: call({ path: "/tanks/main/events", duration_ms: null }),
  }),
  item("api:4", 6, {
    status: 504,
    state: "failed",
    code: "port_timeout",
    api: call({ path: "/tanks/main/forecast", duration_ms: 300_012 }),
  }),
  item("api:3", 20, {
    status: 404,
    state: "failed",
    answer: body(5),
    api: call({ path: "/tanks/spare", duration_ms: 11 }),
  }),
  item("api:2", 21, {
    request: body(3),
    answer: body(4),
    api: call({
      method: "POST",
      path: "/tanks/main/history/temperature/hourly",
      query: "floor=1&format=short",
      duration_ms: 1240,
    }),
  }),
  item("call:1", 60, {
    request: body(1, { parsed: true, parts: [{ text: "Is the tank hot?" }] }),
    answer: body(2, {
      parsed: true,
      parts: [{ text: "The tank is at **52 °C**." }],
    }),
  }),
];

export function trafficAnswer(path: string | undefined): unknown {
  if (path === undefined)
    return {
      items: [
        { ...PEER, last_at: ago(MINUTE), count: 1, api_count: 4 },
        {
          agent_id: hexId(0xa001, 4),
          name: "Tariff watcher",
          deleted: false,
          last_at: ago(5 * HOUR),
          count: 3,
          api_count: 0,
        },
      ],
    } satisfies { items: TrafficThread[] };
  const raw = /\/bodies\/(\d+)$/.exec(path);
  if (raw) return { body: RAW[Number(raw[1])] ?? null, cut: false };
  return {
    peer: PEER,
    items: ITEMS,
    next_cursor: null,
    reads: [],
  } satisfies TrafficPage;
}
