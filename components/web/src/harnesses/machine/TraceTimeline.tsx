/**
 * The timeline of one turn and the facts of one row (TASK-210.27). The agent
 * wrote the spans, and nobody checked them. So their text shows as text
 * only, cut, with its hidden characters visible.
 */
import { useState } from "react";
import type { MachineTrace, TraceRecord } from "../../api/machineTrace";
import { nameText, visible } from "../../components/plainText";
import { ShowMore } from "../../components/ShowMore";
import { LazyDetails } from "../../components/ui";
import { formatDuration } from "../../screens/inspect/activity";
import {
  clockTime,
  formatCount,
  formatUsd,
} from "../../screens/inspect/format";
import {
  barOf,
  rangeOf,
  rowsOf,
  valueText,
  type Category,
  type TraceRow,
} from "./traceRows";

/** The rows, attributes and messages that show before a "more" button. */
const ROWS = 200;
const ITEMS = 50;
/** The characters of a value before and after "Show more". */
const CUT = 400;
const MOST = 50_000;
/** Deeper rows have the indent of this depth. */
const DEPTH_SHOWN = 8;

const CATEGORY: Record<Category, string> = {
  model: "Model call",
  tool: "Tool call",
  channel: "Channel",
  other: "Other",
};

const REFS = [
  "hagent.refs.system_instructions",
  "hagent.refs.input_messages",
  "hagent.refs.output_messages",
];

const iso = (ms: number | null) =>
  ms === null ? null : new Date(ms).toISOString();

const durationOf = (row: TraceRow) =>
  row.end === null ? "" : formatDuration(iso(row.start), iso(row.end));

/** The addresses of the model messages of a row, in order. */
function refsOf(row: TraceRow): string[] {
  return REFS.flatMap((name) => {
    const value = row.span?.attributes?.[name];
    return Array.isArray(value)
      ? value.filter((v): v is string => typeof v === "string")
      : [];
  });
}

export function TraceTimeline({ trace }: { trace: MachineTrace }) {
  const rows = rowsOf(trace);
  const range = rangeOf(rows);
  const [picked, setPicked] = useState<string | null>(null);
  const [limit, setLimit] = useState(ROWS);
  if (rows.length === 0)
    return <p className="meta">The turn has no records yet.</p>;
  // The first model call says most about a turn.
  const selected =
    rows.find((r) => r.key === picked) ??
    rows.find((r) => r.category === "model") ??
    rows[0];
  const categories = (Object.keys(CATEGORY) as Category[]).filter(
    (c) => c !== "other" || rows.some((r) => r.category === c),
  );
  const left = trace.spans_omitted + trace.dropped;
  return (
    <>
      <div className="machine-trace-legend">
        {categories.map((c) => (
          <span key={c} data-category={c}>
            {CATEGORY[c]}
          </span>
        ))}
        <span className="machine-trace-total">
          {`0 – ${formatDuration(iso(range.from), iso(range.to))}`}
        </span>
      </div>
      <ul className="machine-spans" aria-label="Timeline">
        {rows.slice(0, limit).map((row) => {
          const bar = barOf(row, range);
          const depth = Math.min(row.depth, DEPTH_SHOWN);
          return (
            <li key={row.key}>
              <button
                type="button"
                data-category={row.category}
                aria-current={row === selected ? "true" : undefined}
                onClick={() => {
                  setPicked(row.key);
                }}
              >
                <span
                  className="machine-span-name"
                  style={{
                    paddingLeft: `calc(var(--indent) * ${String(depth)})`,
                  }}
                >
                  <bdi>{nameText(row.name)}</bdi>
                  {row.error ? (
                    <span className="machine-turn-errors">error</span>
                  ) : null}
                </span>
                <span className="machine-span-track" aria-hidden="true">
                  {bar ? (
                    <span
                      style={{
                        left: `${bar.left.toFixed(2)}%`,
                        width: `${bar.width.toFixed(2)}%`,
                      }}
                    />
                  ) : null}
                </span>
                <span className="machine-span-time">{durationOf(row)}</span>
              </button>
            </li>
          );
        })}
      </ul>
      {rows.length > limit ? (
        <button
          type="button"
          className="link machine-older"
          onClick={() => {
            setLimit(limit + ROWS);
          }}
        >
          {`${formatCount(rows.length - limit)} more steps`}
        </button>
      ) : null}
      {left > 0 ? (
        <p className="meta">
          {`${formatCount(left)} spans are not here: the trace was too large.`}
        </p>
      ) : null}
      {selected ? (
        <RowDetail
          key={selected.key}
          row={selected}
          rows={rows}
          trace={trace}
        />
      ) : null}
    </>
  );
}

type Fact = [name: string, value: string];

function recordFacts(record: TraceRecord): Fact[] {
  const facts: [string, string | null][] =
    record.type === "model_call"
      ? [
          ["model", `${record.provider} / ${record.model}`],
          [
            "tokens",
            `${formatCount(record.input_tokens)} in (${formatCount(
              record.cache_read_tokens,
            )} cached), ${formatCount(record.output_tokens)} out`,
          ],
          ["cost", formatUsd(record.cost_usd)],
          ["error", record.error],
        ]
      : record.type === "ha_call"
        ? [
            ["tool", record.tool],
            ["decision", record.decision],
            ["reason", record.reason ?? record.reason_code],
            ["status", record.status],
            ["error", record.error],
            [
              "request",
              record.request_omitted
                ? "(too large to show)"
                : valueText(record.request),
            ],
          ]
        : [
            ["title", record.title],
            ["text", record.text],
          ];
  return facts.filter((f): f is Fact => f[1] !== null && f[1] !== "");
}

function RowDetail({
  row,
  rows,
  trace,
}: {
  row: TraceRow;
  rows: TraceRow[];
  trace: MachineTrace;
}) {
  const { span } = row;
  const refs = refsOf(row);
  const others = new Set(rows.filter((r) => r !== row).flatMap(refsOf));
  const shared = refs.filter((r) => others.has(r)).length;
  const reported: Fact[] = span
    ? [
        ...(span.status.message
          ? [["status", span.status.message] satisfies Fact]
          : []),
        ...Object.entries(span.attributes ?? {})
          .filter(([name]) => !REFS.includes(name))
          .map(([name, value]): Fact => [name, valueText(value)]),
      ]
    : [];
  const recorded = row.records.flatMap(recordFacts);
  const events = span?.events ?? [];
  const at = iso(row.start);
  return (
    <section className="machine-span-detail" aria-label="Step">
      <header>
        <strong>
          <bdi>{nameText(row.name)}</bdi>
        </strong>
        <span className="meta">
          {[at ? clockTime(at) : null, durationOf(row)]
            .filter(Boolean)
            .join(" · ")}
        </span>
      </header>
      <Facts facts={row.reported ? recorded : [...recorded, ...reported]} />
      {row.reported ? (
        <>
          <p className="meta">
            Reported by the agent. The app did not check it.
          </p>
          <Facts facts={reported} />
        </>
      ) : null}
      {refs.length > 0 ? (
        <LazyDetails
          summary={`Prompt and reply (${formatCount(refs.length)} message${
            refs.length === 1 ? "" : "s"
          }${shared > 0 ? `, ${formatCount(shared)} shared` : ""})`}
        >
          {() => (
            <Limited
              items={refs}
              render={(address, n) => (
                <Message
                  key={`${String(n)}:${address}`}
                  message={trace.messages[address]}
                  omitted={trace.messages_omitted.includes(address)}
                />
              )}
            />
          )}
        </LazyDetails>
      ) : null}
      {events.length > 0 ? (
        <LazyDetails
          summary={`${formatCount(events.length)} event${
            events.length === 1 ? "" : "s"
          }`}
        >
          {() => (
            <Limited
              items={events}
              render={(event, n) => (
                <div key={n} className="machine-span-message">
                  <span className="meta">
                    {nameText(valueText(event.name ?? "event"))}
                  </span>
                  <Value text={valueText(event.attributes ?? {})} />
                </div>
              )}
            />
          )}
        </LazyDetails>
      ) : null}
    </section>
  );
}

function Facts({ facts }: { facts: Fact[] }) {
  const [all, setAll] = useState(false);
  if (facts.length === 0) return null;
  return (
    <>
      <dl>
        {(all ? facts : facts.slice(0, ITEMS)).map(([name, value], n) => (
          <div key={n}>
            <dt>{nameText(name, 120)}</dt>
            <dd>
              <Value text={value} />
            </dd>
          </div>
        ))}
      </dl>
      {!all && facts.length > ITEMS ? (
        <button
          type="button"
          className="link"
          onClick={() => {
            setAll(true);
          }}
        >
          {`${formatCount(facts.length - ITEMS)} more`}
        </button>
      ) : null}
    </>
  );
}

function Limited<T>({
  items,
  render,
}: {
  items: T[];
  render: (item: T, n: number) => React.ReactNode;
}) {
  const [limit, setLimit] = useState(ITEMS);
  return (
    <>
      {items.slice(0, limit).map(render)}
      {items.length > limit ? (
        <button
          type="button"
          className="link"
          onClick={() => {
            setLimit(limit + ITEMS);
          }}
        >
          {`${formatCount(items.length - limit)} more`}
        </button>
      ) : null}
    </>
  );
}

/** Text of the agent: no Markdown, no link, no command. */
function Value({ text }: { text: string }) {
  const full =
    text.length > MOST
      ? `${text.slice(0, MOST)}\n… ${formatCount(text.length - MOST)} more characters`
      : text;
  return (
    <ShowMore
      full={full}
      cut={text.length > CUT ? text.slice(0, CUT) : null}
      render={(t) => (
        <span className="machine-span-value" dir="auto">
          {visible(t)}
        </span>
      )}
    />
  );
}

function Message({ message, omitted }: { message: unknown; omitted: boolean }) {
  const found = (
    typeof message === "object" && message !== null ? message : {}
  ) as { role?: unknown; parts?: unknown };
  const parts = Array.isArray(found.parts) ? (found.parts as unknown[]) : null;
  const text =
    message === undefined
      ? omitted
        ? "(too large to show)"
        : "(deleted)"
      : parts
        ? parts.map(partText).join("\n")
        : valueText(message);
  return (
    <div className="machine-span-message">
      <span className="meta">
        {typeof found.role === "string" ? nameText(found.role, 40) : "message"}
      </span>
      <Value text={text} />
    </div>
  );
}

function partText(part: unknown): string {
  if (typeof part === "object" && part !== null && "content" in part) {
    const { content } = part;
    if (typeof content === "string") return content;
  }
  return valueText(part);
}
