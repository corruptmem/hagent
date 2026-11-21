import type {
  BilledTokens,
  ByTokenType,
  ProviderCall,
  TokenType,
  Trace,
} from "../../api/types";
import { Card, TableWrap } from "../../components/ui";
import { formatPerMillion, formatRate, formatUsd } from "./format";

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

/**
 * The cache lifetime of a call. TASK-29 adds the lifetime to each provider
 * call; until then the trace shows "–".
 */
function CacheLifetime({ call }: { call: ProviderCall }) {
  return (
    <span className="muted" data-call-id={call.id}>
      –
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
    <td>
      {tokens}
      {reasoning ? (
        <span className="muted"> ({reasoning} reasoning)</span>
      ) : null}
      {rates && costs ? (
        <div className="muted">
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
 * The cost of an invocation: totals by token type, then each provider call
 * with its tokens, rates, cost by type, cache hit ratio and cost source.
 */
export function TraceCost({ trace }: { trace: Trace }) {
  const { cost, provider_calls: calls } = trace;
  return (
    <Card title={`Cost: ${formatUsd(cost.total_usd)}`}>
      <p className="muted">
        {cost.input_tokens} input tokens ({cost.uncached_input_tokens} uncached,{" "}
        {cost.cache_read_tokens} cached read, {cost.cache_write_tokens} cached
        write) · {cost.output_tokens} output tokens ({cost.reasoning_tokens}{" "}
        reasoning) · cache hit ratio {formatRate(cost.cache_hit_ratio)}
      </p>
      {calls.length > 0 ? (
        <>
          <TableWrap>
            <table className="data" aria-label="Cost by token type">
              <thead>
                <tr>
                  <th>Token type</th>
                  <th>Tokens</th>
                  <th>Cost</th>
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
                  <th scope="row">Total</th>
                  <td />
                  <td>{formatUsd(cost.total_usd)}</td>
                </tr>
              </tbody>
            </table>
          </TableWrap>
          {cost.unpriced_calls > 0 ? (
            <p className="muted">
              {cost.unpriced_calls} calls had no price, so the costs by token
              type do not include them.
            </p>
          ) : null}
          <TableWrap>
            <table className="data" aria-label="Provider calls">
              <thead>
                <tr>
                  <th>Type</th>
                  <th>Model</th>
                  {TYPES.map(({ type, label }) => (
                    <th key={type}>{label}</th>
                  ))}
                  <th>Cache hit</th>
                  <th>Cache lifetime</th>
                  <th>Cost</th>
                  <th>Source</th>
                </tr>
              </thead>
              <tbody>
                {calls.map((c) => (
                  <tr key={c.id}>
                    <td>
                      {callLabel(c)}
                      {c.status === "error" ? (
                        <div className="error">{c.error ?? "error"}</div>
                      ) : null}
                    </td>
                    <td>
                      {c.provider}/{c.model}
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
                    <td>{formatUsd(c.cost_usd)}</td>
                    <td>{costSourceText(c)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        </>
      ) : null}
    </Card>
  );
}
