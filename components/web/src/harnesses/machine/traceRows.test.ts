/** TASK-210.27: the rows of the timeline from spans that can be anything. */
import { nameText, visible } from "../../components/plainText";
import { describe, expect, it } from "vitest";
import type {
  MachineTrace,
  TraceRecord,
  TraceSpan,
} from "../../api/machineTrace";
import { barOf, rangeOf, rowsOf, valueText } from "./traceRows";

const span = (id: string, more: Partial<TraceSpan> = {}): TraceSpan => ({
  span_id: id,
  parent_span_id: null,
  name: id,
  type: "span",
  start: "2026-12-10T07:00:00Z",
  end: "2026-12-10T07:00:10Z",
  status: { code: "unset", message: "" },
  resource: null,
  scope: null,
  reported: true,
  children: [],
  ...more,
});

const message = (id: string, of: string | null, at: string): TraceRecord => ({
  type: "message",
  id,
  span_id: of,
  at,
  ended_at: null,
  kind: "text",
  title: id,
  text: null,
  request_id: null,
});

const trace = (spans: TraceSpan[], records: TraceRecord[] = []) =>
  ({ spans, records }) as unknown as MachineTrace;

describe("rowsOf", () => {
  it("puts an app record below its span, and keeps one without a span", () => {
    const rows = rowsOf(
      trace(
        [
          span("a", {
            children: [span("b", { start: "2026-12-10T07:00:05Z" })],
          }),
        ],
        [
          message("early", "a", "2026-12-10T07:00:01Z"),
          message("late", "a", "2026-12-10T07:00:09Z"),
          message("lost", "gone", "2026-12-10T07:00:02Z"),
          message("none", null, "2026-12-10T07:00:01Z"),
        ],
      ),
    );
    expect(rows.map((r) => [r.name, r.depth])).toEqual([
      ["a", 0],
      ["early", 1],
      ["b", 1],
      ["late", 1],
      ["none", 0],
      ["lost", 0],
    ]);
  });

  it("flattens a very deep tree with no recursion", () => {
    let deep = span("end");
    for (let n = 0; n < 50_000; n += 1)
      deep = span(String(n), { children: [deep] });
    expect(rowsOf(trace([deep]))).toHaveLength(50_001);
  });
});

describe("the place of a bar", () => {
  it("does not let a wrong clock stretch the timeline", () => {
    const rows = rowsOf(
      trace([
        span("app", { reported: false }),
        span("old", { start: "1970-01-01T00:00:00Z" }),
        span("future", { end: "2099-01-01T00:00:00Z" }),
        span("back", {
          start: "2026-12-10T07:00:08Z",
          end: "2026-12-10T07:00:02Z",
        }),
        span("bad", { start: "x", end: null }),
      ]),
    );
    const range = rangeOf(rows);
    expect(range.to - range.from).toBe(10_000);
    const bars = Object.fromEntries(rows.map((r) => [r.name, barOf(r, range)]));
    expect(bars).toEqual({
      app: { left: 0, width: 100 },
      old: { left: 0, width: 100 },
      future: { left: 0, width: 100 },
      back: { left: 80, width: 0 },
      bad: null,
    });
  });

  it("gives a trace of no length a full bar", () => {
    const at = "2026-12-10T07:00:00Z";
    const rows = rowsOf(trace([span("a", { start: at, end: at })]));
    expect(rows.map((r) => barOf(r, rangeOf(rows)))).toEqual([
      { left: 0, width: 100 },
    ]);
    expect(rangeOf([])).toEqual({ from: 0, to: 0 });
  });
});

describe("the text of a span", () => {
  it("shows the hidden characters", () => {
    expect(visible("a\u0000b​c‮d\te\n")).toBe(
      "a⟨U+0000⟩b⟨U+200B⟩c⟨U+202E⟩d\te\n",
    );
    expect(nameText("a\n\tb")).toBe("a b");
    expect(nameText("")).toBe("(no name)");
    expect(nameText("x".repeat(500))).toHaveLength(201);
  });

  it("makes text of each value", () => {
    expect(valueText("<b>")).toBe("<b>");
    expect(valueText(null)).toBe("null");
    expect(valueText([1, "a"])).toBe('[\n 1,\n "a"\n]');
    const loop: unknown[] = [];
    loop.push(loop);
    expect(valueText(loop)).toBe("(the value has too many levels)");
  });
});
