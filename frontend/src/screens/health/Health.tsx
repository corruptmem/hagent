import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";
import { api } from "../../api/client";
import { diagnosticsQuery, keys, sandboxQuery } from "../../api/queries";
import type { DatabaseSize, LoopFigures, SandboxStatus } from "../../api/types";
import { formatDate } from "../../components/dateTime";
import { formatBytes } from "../../components/format";
import {
  CodeBlock,
  ErrorMessage,
  LazyDetails,
  Loading,
  PageHeader,
  TableWrap,
} from "../../components/ui";
import {
  formatMs,
  GAP_MS,
  HEALTH_TONE,
  PULSE_HISTORY,
  SLOW_MS,
  summarize,
  usePulse,
  type PulseSummary,
} from "../../pulse";
import { ago } from "../inspect/format";
import { PulseChart } from "./PulseChart";

/** How often the page reads the sandbox and the diagnostics again. */
const REFRESH_MS = 10_000;

/**
 * The System health page (TASK-231.1): the responsiveness of the app (live,
 * each second), the memory of the host, the database, the code sandbox and
 * the stalls.
 */
export function Health() {
  const diagnostics = useQuery(diagnosticsQuery());
  const sandbox = useQuery({
    ...sandboxQuery(),
    refetchInterval: REFRESH_MS,
  });
  const loop = diagnostics.data?.loop;
  return (
    <section className="health">
      <PageHeader title="System health" />
      <Responsiveness loop={loop} />
      <div className="health-pair">
        <Memory sandbox={sandbox.data} error={sandbox.error} />
        <Database
          database={diagnostics.data?.database ?? null}
          pending={diagnostics.isPending}
          error={diagnostics.error}
        />
      </div>
      <SandboxCheck data={sandbox.data} pending={sandbox.isPending} />
      <Stalls loop={loop} pending={diagnostics.isPending} />
    </section>
  );
}

function HealthCard({
  title,
  label,
  aside,
  children,
}: {
  title: string;
  label?: string;
  aside?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="card health-card" aria-label={label ?? title}>
      <header className="health-card-head">
        <h2>{title}</h2>
        {aside}
      </header>
      {children}
    </section>
  );
}

/** Figures as tiles: the value above its name. */
function Tiles({ items }: { items: readonly [string, string][] }) {
  return (
    <dl className="pulse-tiles">
      {items.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd className="num">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** One status line with a coloured dot. */
function StatusLine({
  tone,
  label,
  quiet = false,
  children,
}: {
  tone: "success" | "warning" | "error" | "neutral";
  label: string;
  /** No screen reader announcement of a change: for a text that can
   * change each second. */
  quiet?: boolean;
  children: ReactNode;
}) {
  return (
    <p
      className={`health-line ${tone}`}
      role="status"
      aria-label={label}
      aria-live={quiet ? "off" : undefined}
    >
      {children}
    </p>
  );
}

function responsivenessText(summary: PulseSummary, stallMs: number): string {
  switch (summary.health) {
    case "healthy":
      return `Healthy. Each pause in the last 2 minutes was ${String(SLOW_MS)} ms or less.`;
    case "slow":
      return `Slow. The longest pause in the last 2 minutes was ${formatMs(summary.slowestMs)}.`;
    case "stalled":
      return summary.nowMs != null && summary.nowMs > GAP_MS
        ? `Stalled. The app sent no value for ${formatMs(summary.nowMs)}.`
        : `Stalled. A pause in the last 2 minutes was longer than ${String(stallMs)} ms.`;
    case "connecting":
      return "Waiting for the first values.";
    case "offline":
      return "No connection to the app.";
  }
}

function Responsiveness({ loop }: { loop: LoopFigures | undefined }) {
  const { pulse, now } = usePulse();
  const summary = summarize(pulse, now, PULSE_HISTORY);
  const live = pulse.connection === "open";
  return (
    <HealthCard
      title="Responsiveness"
      aside={
        <span className={`live-mark${live ? " on" : ""}`}>
          {live ? "Live, each second" : "Not live"}
        </span>
      }
    >
      <div className="health-chart">
        <PulseChart
          values={summary.window}
          stallMs={pulse.stallMs}
          height={120}
          slots={PULSE_HISTORY}
          line
        />
        <div className="pulse-axis" aria-hidden="true">
          <span>2 min ago</span>
          <span>now</span>
        </div>
      </div>
      <Tiles
        items={[
          ["Now", formatMs(summary.nowMs)],
          ["Slowest, 2 min", formatMs(summary.slowestMs)],
          [
            "Slowest since start",
            loop ? formatMs(loop.max_lag_seconds * 1000) : "–",
          ],
          ["Stalls", loop ? String(loop.stall_count) : "–"],
        ]}
      />
      <StatusLine
        tone={HEALTH_TONE[summary.health]}
        label="Responsiveness status"
        quiet
      >
        {responsivenessText(summary, pulse.stallMs)}
      </StatusLine>
    </HealthCard>
  );
}

/** MiB as text, for example "256 MiB" or "5.1 GiB". */
function mib(value: number | null | undefined): string {
  if (value == null) return "–";
  return value >= 1024
    ? `${(value / 1024).toFixed(1)} GiB`
    : `${String(value)} MiB`;
}

function Memory({
  sandbox,
  error,
}: {
  sandbox: SandboxStatus | undefined;
  error: unknown;
}) {
  const guard = sandbox?.memory_guard;
  const pressure = guard?.pressure_now_percent;
  return (
    <HealthCard
      title="Memory"
      aside={
        <Link
          to="/settings/$scope/$page"
          params={{ scope: "general", page: "system" }}
          className="health-aside-link"
        >
          Limits in Settings
        </Link>
      }
    >
      <ErrorMessage error={error} />
      {guard ? (
        <>
          <Tiles
            items={[
              ["Free on the host", mib(guard.available_mb)],
              [
                "Reserved memory",
                guard.min_available_mb ? mib(guard.min_available_mb) : "Off",
              ],
              [
                "Memory pressure",
                pressure == null ? "–" : `${pressure.toFixed(1)} %`,
              ],
              [
                "Memory pressure limit",
                guard.pressure_percent
                  ? `${String(guard.pressure_percent)} %`
                  : "Off",
              ],
            ]}
          />
          <StatusLine
            tone={guard.stops ? "warning" : "success"}
            label="Memory status"
          >
            {guard.stops
              ? `${String(guard.stops)} sandbox ${guard.stops === 1 ? "run" : "runs"} stopped for memory since start.`
              : "No sandbox run stopped for memory since start."}
          </StatusLine>
        </>
      ) : error ? null : (
        <Loading />
      )}
    </HealthCard>
  );
}

function bytes(value: number | null): string {
  return value == null ? "–" : formatBytes(value);
}

function Database({
  database,
  pending,
  error,
}: {
  database: DatabaseSize | null;
  pending: boolean;
  error: unknown;
}) {
  const warning = database?.warning_mb ?? 0;
  return (
    <HealthCard title="Database">
      <ErrorMessage error={error} />
      {database ? (
        <>
          <Tiles
            items={[
              ["In use", bytes(database.used_bytes)],
              ["Free space in the file", bytes(database.free_bytes)],
              ["Write-ahead log", bytes(database.wal_bytes)],
            ]}
          />
          <StatusLine
            tone={database.large ? "warning" : "success"}
            label="Database status"
          >
            {!warning
              ? "The size warning is off."
              : database.large
                ? `Above the ${mib(warning)} warning. HA shows a repair issue.`
                : `Under the ${mib(warning)} warning.`}
          </StatusLine>
        </>
      ) : pending ? (
        <Loading />
      ) : null}
    </HealthCard>
  );
}

function sandboxText(data: SandboxStatus): string {
  const checked = data.checked_at
    ? ` Checked ${formatDate(data.checked_at)}.`
    : "";
  if (!data.available)
    return `Does not work: ${data.reason ?? "unknown reason"}.${checked}`;
  const mode =
    data.mode === "isolated_uid"
      ? "one user per workspace"
      : "the same user as the app";
  return `Works, with ${mode}.${checked}`;
}

function SandboxCheck({
  data,
  pending,
}: {
  data: SandboxStatus | undefined;
  pending: boolean;
}) {
  const client = useQueryClient();
  const probe = useMutation({
    mutationFn: api.probeSandbox,
    onSuccess: (result) => {
      client.setQueryData(keys.sandbox, result);
    },
  });
  return (
    <HealthCard
      title="Code sandbox"
      aside={
        <button
          type="button"
          className="small"
          disabled={probe.isPending}
          aria-busy={probe.isPending}
          onClick={() => {
            probe.mutate();
          }}
        >
          Check again
        </button>
      }
    >
      <ErrorMessage error={probe.error} />
      {data ? (
        <StatusLine
          tone={data.available ? "success" : "error"}
          label="Sandbox status"
        >
          {sandboxText(data)}
        </StatusLine>
      ) : pending ? (
        <Loading />
      ) : null}
    </HealthCard>
  );
}

function stallLength(seconds: number | null): string {
  return seconds == null ? "Goes on" : formatMs(seconds * 1000);
}

function Stalls({
  loop,
  pending,
}: {
  loop: LoopFigures | undefined;
  pending: boolean;
}) {
  const stallMs =
    loop?.stall_ms ?? Math.round((loop?.stall_seconds ?? 0.5) * 1000);
  return (
    <HealthCard
      title="Stalls"
      aside={
        <span className="health-aside">Pauses longer than {stallMs} ms</span>
      }
    >
      {!loop ? (
        pending ? (
          <Loading />
        ) : null
      ) : loop.stalls.length === 0 ? (
        <p className="health-empty">
          No stalls since the app started
          {loop.started_at ? ` (${ago(loop.started_at)})` : ""}.
        </p>
      ) : (
        <>
          {loop.stall_count > loop.stalls.length ? (
            <p className="health-empty">
              The last {loop.stalls.length} of {loop.stall_count} stalls.
            </p>
          ) : null}
          <TableWrap>
            <table className="data cards" aria-label="Stalls">
              <thead>
                <tr>
                  <th scope="col">Started</th>
                  <th scope="col">Length</th>
                  <th scope="col">Cause</th>
                  <th scope="col">Stack</th>
                </tr>
              </thead>
              <tbody>
                {loop.stalls.map((stall) => (
                  <tr key={stall.started_at}>
                    <td data-label="Started" className="col-started">
                      {formatDate(stall.started_at)}
                    </td>
                    <td data-label="Length" className="col-length num">
                      {stallLength(stall.seconds)}
                    </td>
                    <td data-label="Cause" className="col-cause">
                      {stall.starved
                        ? "The app did not run"
                        : "A blocking call"}
                    </td>
                    <td className="col-stack">
                      <LazyDetails summary="Stack">
                        {() => (
                          <CodeBlock label="Stack of the stall">
                            {stall.stack.join("")}
                          </CodeBlock>
                        )}
                      </LazyDetails>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        </>
      )}
    </HealthCard>
  );
}
