import { ExplainedHeader } from "../../components/Explain";
import { RequestId } from "../../components/RequestId";
import type {
  BilledTokens,
  CacheLifetime as CacheLifetimeId,
  ByTokenType,
  ProviderCall,
  TokenType,
  Trace,
} from "../../api/types";
import { Card, LazyDetails, TableWrap } from "../../components/ui";
import {
  clockTime,
  formatCount,
  formatPerMillion,
  formatRate,
  formatTokens,
  formatUsd,
  when,
} from "./format";
import { formatDuration } from "./activity";

/** The token types in display order, with their token field. */
const TYPES: { type: TokenType; label: string; field: keyof BilledTokens }[] = [
  { type: "input", label: "Uncached input", field: "uncached_input_tokens" },
  { type: "cache_read", label: "Cache read", field: "cache_read_tokens" },
  { type: "cache_write", label: "Cache write", field: "cache_write_tokens" },
  { type: "output", label: "Output", field: "output_tokens" },
];

const SOURCES: Record<string, string> = {
  provider: "reported by the provider",
  price_table: "computed from the price table",
  reserved: "no price: the reserved amount counts",
  estimated:
    "no usage reported: an estimate from the input and the streamed output",
  refused: "the provider refused the request: no cost",
  none: "no cost",
};

/** Where the cost of a call comes from, and the price table entry used. */
function costSourceText(call: ProviderCall): string {
  const parts = [SOURCES[call.cost_source] ?? call.cost_source];
  if (call.price_source) {
    const version = call.price_version ? ` ${call.price_version}` : "";
    parts.push(`price table entry: ${call.price_source}${version}`);
  }
  if (call.cost_source === "provider" && call.computed_cost_usd !== null) {
    const drift =
      call.drift === null
        ? ""
        : ` (${call.drift >= 0 ? "+" : ""}${String(Math.round(call.drift * 100))}%)`;
    parts.push(`price table: ${formatUsd(call.computed_cost_usd)}${drift}`);
  }
  return parts.join("; ");
}

const LIFETIMES: Record<CacheLifetimeId, string> = {
  in_memory: "In memory",
  "5m": "5 minutes",
  "30m": "30 minutes",
  "1h": "1 hour",
  "12h": "12 hours",
  "24h": "24 hours",
};

/**
 * The cache lifetime of a call: the lifetime that the request named, or
 * the provider default (marked so). "–" when the lifetime is not known.
 */
function CacheLifetime({ call }: { call: ProviderCall }) {
  if (call.cache_lifetime === null) {
    return (
      <span className="muted" data-call-id={call.id}>
        –
      </span>
    );
  }
  return (
    <span data-call-id={call.id}>
      {LIFETIMES[call.cache_lifetime]}
      {call.cache_lifetime_sent ? null : (
        <span className="muted"> (provider default)</span>
      )}
    </span>
  );
}

/**
 * The requested reasoning effort of a call (task-40): the effort of the
 * model reference. Pydantic AI can send a near level instead (for example
 * minimal as low). "–" when the definition set none. "(not sent)" when the
 * model has no reasoning, so the request left the effort out.
 */
function ReasoningEffort({ call }: { call: ProviderCall }) {
  if (call.reasoning_effort === null) {
    return <span className="muted">–</span>;
  }
  return (
    <span>
      {call.reasoning_effort}
      {call.reasoning_effort_sent ? null : (
        <span className="muted"> (not sent)</span>
      )}
    </span>
  );
}

/** Tokens of one type, with the rate and the cost below them. */
function TypeCell({
  tokens,
  type,
  rates,
  costs,
  reasoning,
}: {
  tokens: number;
  type: TokenType;
  rates: ByTokenType | null;
  costs: ByTokenType | null;
  reasoning?: number | undefined;
}) {
  return (
    <td className="num token-cell">
      {formatCount(tokens)}
      {reasoning ? (
        <span className="muted"> ({reasoning} reasoning)</span>
      ) : null}
      {rates && costs ? (
        <div className="muted formula">
          × {formatPerMillion(rates[type])} = {formatUsd(costs[type])}
        </div>
      ) : null}
    </td>
  );
}

function callLabel(call: ProviderCall): string {
  return call.purpose && call.purpose !== call.call_type
    ? `${call.call_type} (${call.purpose})`
    : call.call_type;
}

/**
 * The time of a call: its start and how long it ran. A failed call (an
 * error or a timeout) ran until its error, so its duration says how long
 * the app waited. Its tokens are the usage that the provider reported
 * before the error. The error line adds what the call streamed (TASK-110).
 */
function CallTime({ call }: { call: ProviderCall }) {
  return (
    <td title={`${when(call.started_at)} to ${when(call.finished_at)}`}>
      {clockTime(call.started_at)}
      <div className="muted">
        {formatDuration(call.started_at, call.finished_at)}
      </div>
    </td>
  );
}

/** What a failed call streamed before the error (TASK-110), or "". */
function streamText(stats: ProviderCall["stream"]): string {
  if (!stats) return "";
  if (!stats.streamed) return "; not streamed";
  if (stats.events === 0) return "; no output received";
  const silent = formatDuration(
    new Date(0).toISOString(),
    new Date(stats.silent_s * 1000).toISOString(),
  );
  const parts = Object.values(stats.parts).reduce((a, b) => a + b, 0);
  return (
    `; last output ${silent} before the end` +
    `; about ${formatTokens(stats.estimated_output_tokens)} tokens streamed` +
    ` in ${String(parts)} ${parts === 1 ? "part" : "parts"}`
  );
}

/** The error line of a failed call: the error, how long the call ran and
 * the output it got before the error. */
function callError(call: ProviderCall): string {
  const ran = formatDuration(call.started_at, call.finished_at);
  const output = `${formatCount(call.output_tokens)} output tokens recorded`;
  return `${call.error ?? "error"} (after ${ran}${streamText(call.stream)}; ${output})`;
}

/**
 * The cost of an invocation: totals by token type, then each provider call
 * with its tokens, rates, cost by type, cache hit ratio and cost source.
 */
/** One line about the provider calls: count, models and errors. */
function callsLine(calls: ProviderCall[]): string {
  const models = [...new Set(calls.map((c) => `${c.provider}/${c.model}`))];
  const errors = calls.filter((c) => c.status === "error").length;
  const count = `${String(calls.length)} provider call${calls.length === 1 ? "" : "s"}`;
  return `${count}: ${models.join(", ")}${
    errors ? `; ${String(errors)} failed` : ""
  }`;
}

/**
 * `compact` (the side panel) shows one line about the provider calls and
 * opens the tables on request.
 */
export function TraceCost({
  trace,
  compact = false,
}: {
  trace: Trace;
  compact?: boolean;
}) {
  const { cost, provider_calls: calls } = trace;
  const priceTableTotal = TYPES.reduce((sum, t) => sum + cost.costs[t.type], 0);
  const reported = calls.filter((c) => c.cost_source === "provider").length;
  // Compare in pico-USD, the unit of the meter.
  const differs =
    Math.round(priceTableTotal * 1e12) !== Math.round(cost.total_usd * 1e12);
  const tables = (
    <>
      <TableWrap>
        <table className="data" aria-label="Cost by token type">
          <thead>
            <tr>
              <th>Token type</th>
              <th>Tokens</th>
              <th>Price table cost</th>
            </tr>
          </thead>
          <tbody>
            {TYPES.map(({ type, label, field }) => (
              <tr key={type}>
                <td>{label}</td>
                <td>{cost[field]}</td>
                <td>{formatUsd(cost.costs[type])}</td>
              </tr>
            ))}
            <tr>
              <th scope="row">Price table total</th>
              <td />
              <td>{formatUsd(priceTableTotal)}</td>
            </tr>
            <tr>
              <th scope="row">Cost that counts</th>
              <td />
              <td>{formatUsd(cost.total_usd)}</td>
            </tr>
          </tbody>
        </table>
      </TableWrap>
      {differs ? (
        <p className="muted" aria-label="Cost difference">
          The cost that counts is not the price table total: {reported} calls
          have a cost reported by the provider, and {cost.unpriced_calls} calls
          had no price (the reserved amount counts). The Source column of each
          call gives the detail.
        </p>
      ) : null}
      <TableWrap>
        <table className="data provider-calls" aria-label="Provider calls">
          <thead>
            <tr>
              <th>Type</th>
              <th>Started</th>
              <th>Model</th>
              {TYPES.map(({ type, label }) => (
                <th key={type}>{label}</th>
              ))}
              <ExplainedHeader label="Cache hit" term="cost.cache_hit" />
              <ExplainedHeader
                label="Cache lifetime"
                term="cost.cache_lifetime"
              />
              <ExplainedHeader
                label="Requested effort"
                term="cost.reasoning_effort"
              />
              <th>Cost</th>
              <ExplainedHeader label="Source" term="cost.source" />
            </tr>
          </thead>
          <tbody>
            {calls.map((c) => (
              <tr key={c.id}>
                <td>
                  {callLabel(c)}
                  {c.status === "error" ? (
                    <div className="error">{callError(c)}</div>
                  ) : null}
                  <RequestId id={c.request_id} />
                </td>
                <CallTime call={c} />
                <td>
                  {c.provider}/{c.model}
                  {c.upstream ? (
                    <div className="muted">via {c.upstream}</div>
                  ) : null}
                </td>
                {TYPES.map(({ type, field }) => (
                  <TypeCell
                    key={type}
                    type={type}
                    tokens={c[field]}
                    rates={c.rates}
                    costs={c.costs}
                    reasoning={
                      type === "output" ? c.reasoning_tokens : undefined
                    }
                  />
                ))}
                <td>{formatRate(c.cache_hit_ratio)}</td>
                <td>
                  <CacheLifetime call={c} />
                </td>
                <td>
                  <ReasoningEffort call={c} />
                </td>
                <td>{formatUsd(c.cost_usd)}</td>
                <td>{costSourceText(c)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>
    </>
  );
  return (
    <Card title={`Cost: ${formatUsd(cost.total_usd)}`}>
      <p className="muted">
        {cost.input_tokens} input tokens ({cost.uncached_input_tokens} uncached,{" "}
        {cost.cache_read_tokens} cached read, {cost.cache_write_tokens} cached
        write) · {cost.output_tokens} output tokens ({cost.reasoning_tokens}{" "}
        reasoning) · cache hit ratio {formatRate(cost.cache_hit_ratio)}
      </p>
      {calls.length > 0 ? (
        compact ? (
          <LazyDetails summary={callsLine(calls)}>{() => tables}</LazyDetails>
        ) : (
          tables
        )
      ) : null}
    </Card>
  );
}
