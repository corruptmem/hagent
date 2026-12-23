import type {
  InvocationBucket,
  InvocationPath,
  InvocationSummaryReport,
} from "../../api/types";
import { Explain } from "../../components/Explain";
import { bucketLabel, bucketRange } from "./activity";
import { formatRate, formatUsd } from "./format";

type SummaryPath = InvocationPath | "none";

/** The paths in stack order, from the bottom of a bar. */
const SUMMARY_PATHS: { path: SummaryPath; label: string }[] = [
  { path: "rule", label: "rule" },
  { path: "agent_turn", label: "agent turn" },
  { path: "fallback", label: "fallback" },
  { path: "code", label: "code" },
  { path: "conversation", label: "conversation" },
  { path: "machine", label: "machine" },
  { path: "none", label: "not finished" },
];

function barLabel(bucket: InvocationBucket): string {
  const parts = SUMMARY_PATHS.filter((p) => bucket.by_path[p.path] > 0).map(
    (p) => `${String(bucket.by_path[p.path])} ${p.label}`,
  );
  const count = `${String(bucket.count)} invocation${bucket.count === 1 ? "" : "s"}`;
  return `${bucketRange(bucket.start, bucket.end)}: ${count}${
    parts.length ? ` (${parts.join(", ")})` : ""
  }, ${formatUsd(bucket.cost_usd)}`;
}

/**
 * The summary header of the activity log: the totals of the range and a
 * stacked bar for each bucket, by path. A bar is a button: a press
 * filters the list to its bucket, a second press removes the filter.
 */
export function InvocationSummary({
  report,
  selected,
  onSelect,
}: {
  report: InvocationSummaryReport;
  selected: string | null;
  onSelect: (bucket: InvocationBucket | null) => void;
}) {
  const { total, buckets } = report;
  const max = Math.max(1, ...buckets.map((b) => b.count));
  const finished = total.count - total.by_path.none;
  const ruleShare = finished > 0 ? total.by_path.rule / finished : null;
  const first = buckets[0];
  const middle = buckets[Math.floor(buckets.length / 2)];
  const last = buckets.at(-1);
  return (
    <section className="activity-summary" aria-label="Activity summary">
      <dl className="activity-totals">
        <div>
          <dt>Invocations</dt>
          <dd>{total.count}</dd>
        </div>
        <div>
          <dt>Cost</dt>
          <dd>{formatUsd(total.cost_usd)}</dd>
        </div>
        <div>
          <dt>
            Answered by rules <Explain term="activity.rule_share" />
          </dt>
          <dd>{formatRate(ruleShare)}</dd>
        </div>
        <div>
          <dt>Fallbacks</dt>
          <dd>{total.by_path.fallback}</dd>
        </div>
      </dl>
      <div
        className="activity-chart"
        role="group"
        aria-label={`Invocations per ${report.bucket}`}
      >
        {buckets.map((bucket) => {
          const pressed = selected === bucket.start;
          return (
            <button
              key={bucket.start}
              type="button"
              className="activity-bar"
              aria-pressed={pressed}
              aria-label={barLabel(bucket)}
              title={barLabel(bucket)}
              disabled={bucket.count === 0 && !pressed}
              onClick={() => {
                onSelect(pressed ? null : bucket);
              }}
            >
              <span
                className="activity-stack"
                style={{ height: `${String((bucket.count / max) * 100)}%` }}
              >
                {SUMMARY_PATHS.map(({ path }) =>
                  bucket.by_path[path] > 0 ? (
                    <span
                      key={path}
                      className={`activity-segment path-${path}`}
                      style={{ flexGrow: bucket.by_path[path] }}
                    />
                  ) : null,
                )}
              </span>
            </button>
          );
        })}
      </div>
      {first && last && middle ? (
        <div className="activity-axis" aria-hidden="true">
          <span>{bucketLabel(first.start, report.bucket)}</span>
          <span>{bucketLabel(middle.start, report.bucket)}</span>
          <span>{bucketLabel(last.start, report.bucket)}</span>
        </div>
      ) : null}
      <ul className="activity-legend" aria-label="Paths">
        {SUMMARY_PATHS.map(({ path, label }) => (
          <li key={path}>
            <span className={`activity-swatch path-${path}`} aria-hidden />
            {label} {total.by_path[path]}
          </li>
        ))}
      </ul>
    </section>
  );
}
