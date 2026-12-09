import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../../api/client";
import {
  agentsQuery,
  diagnosticsQuery,
  keys,
  memoryReportQuery,
} from "../../api/queries";
import type {
  CgroupMemory,
  DatabaseSize,
  DiagnosticsPatch,
  LoopFigures,
  MemoryReport,
  MemorySum,
  ProcessRole,
} from "../../api/types";
import { formatDate } from "../../components/dateTime";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Toggletip } from "../../components/Explain";
import { formatBytes } from "../../components/format";
import { TableWrap } from "../../components/ui/TableWrap";
import { DIAGNOSTICS_TEXT, SETTINGS_SECTIONS } from "../../help";

const SECTION = SETTINGS_SECTIONS.diagnostics;

const ROLE_NAMES: Record<ProcessRole, string> = {
  app: "App",
  code_worker: "Code workers",
  sandbox: "Sandbox runs",
  render_worker: "Template workers",
  child: "Other app children",
  other: "Other processes",
};

function seconds(value: number): string {
  return value < 1
    ? `${String(Math.round(value * 1000))} ms`
    : `${value.toFixed(1)} s`;
}

function bytes(value: number | null | undefined): string {
  return value == null ? "unknown" : formatBytes(value);
}

/** One line: the used and the file size of the database (TASK-219). */
function databaseLine(db: DatabaseSize): string {
  const parts = [
    `Database: ${bytes(db.used_bytes)} used, file ${bytes(db.file_bytes)}, free ${bytes(db.free_bytes)}, WAL ${bytes(db.wal_bytes)}.`,
  ];
  if (db.warning_mb) {
    parts.push(
      db.large
        ? `Above the warning of ${String(db.warning_mb)} MiB: HA shows a repair issue.`
        : `Warning above ${String(db.warning_mb)} MiB.`,
    );
  }
  return parts.join(" ");
}

/** One line: the recent and the largest loop delay, and the last stall. */
function loopLine(loop: LoopFigures): string {
  const minutes = Math.round(loop.window_seconds / 60);
  const parts = [
    `Largest loop delay: ${seconds(loop.recent_max_lag_seconds)} in the last ${String(minutes)} min, ${seconds(loop.max_lag_seconds)} since the start.`,
  ];
  if (loop.stalled) parts.push("The loop stalls now.");
  const last = loop.stalls[0];
  if (last) {
    const length = last.seconds == null ? "" : ` (${seconds(last.seconds)})`;
    parts.push(
      `Stalls: ${String(loop.stall_count)}, the last at ${formatDate(last.started_at)}${length}.`,
    );
  } else {
    parts.push("No stalls.");
  }
  return parts.join(" ");
}

/** The container line: memory use, then pressure and CPU throttle. */
function containerLine(cgroup: CgroupMemory): string {
  if (!cgroup.available) return `not readable: ${cgroup.reason}.`;
  const parts = [
    `${bytes(cgroup.current_bytes)} in use (anonymous ${bytes(cgroup.anon_bytes)}, file cache ${bytes(cgroup.file_bytes)}), swap ${bytes(cgroup.swap_bytes)}, peak ${bytes(cgroup.peak_bytes)}.`,
  ];
  const some = cgroup.memory_pressure?.some?.avg10;
  if (some != null) {
    parts.push(`Memory pressure ${some.toFixed(1)} % in the last 10 s.`);
  }
  const throttled = cgroup.cpu?.throttled_usec;
  if (throttled != null) {
    parts.push(`CPU limit throttled ${seconds(throttled / 1e6)} in all.`);
  }
  return parts.join(" ");
}

function SumCells({ sum }: { sum: MemorySum }) {
  return (
    <>
      <td className="num">{String(sum.processes)}</td>
      <td className="num">{formatBytes(sum.rss_bytes)}</td>
      <td className="num">
        {formatBytes(sum.pss_bytes)}
        {sum.pss_complete ? "" : " +"}
      </td>
      <td className="num">{formatBytes(sum.swap_bytes)}</td>
    </>
  );
}

function MemoryView({ report }: { report: MemoryReport }) {
  const agents = useQuery(agentsQuery());
  const names = new Map((agents.data ?? []).map((a) => [a.id, a.name]));
  const cgroup = report.cgroup;
  const growth = report.allocations.growth ?? [];
  return (
    <div className="diagnostics-memory">
      <p aria-label="Container memory">
        Container{" "}
        <Toggletip name="Container memory">
          {DIAGNOSTICS_TEXT.container}
        </Toggletip>
        : {containerLine(cgroup)}
      </p>
      <TableWrap>
        <table className="data" aria-label="Process memory">
          <thead>
            <tr>
              <th scope="col">
                Processes{" "}
                <Toggletip name="Process memory">
                  {DIAGNOSTICS_TEXT.processes}
                </Toggletip>
              </th>
              <th scope="col">Count</th>
              <th scope="col">RSS</th>
              <th scope="col">PSS</th>
              <th scope="col">Swap</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(report.totals.roles).map(([role, sum]) => (
              <tr key={role}>
                <th scope="row">{ROLE_NAMES[role as ProcessRole]}</th>
                <SumCells sum={sum} />
              </tr>
            ))}
            {report.totals.agents.map((sum) => (
              <tr key={sum.agent_id}>
                <th scope="row">
                  Agent {names.get(sum.agent_id) ?? sum.agent_id.slice(0, 8)}
                </th>
                <SumCells sum={sum} />
              </tr>
            ))}
            <tr>
              <th scope="row">All</th>
              <SumCells sum={report.totals.all} />
            </tr>
          </tbody>
        </table>
      </TableWrap>
      {report.allocations.enabled ? (
        <>
          <p>
            Python memory traced: {bytes(report.allocations.traced_bytes)}{" "}
            (trace cost {bytes(report.allocations.overhead_bytes)}). Growth
            since the previous report (
            {formatDate(report.allocations.since ?? report.now)}){" "}
            <Toggletip name="Allocation growth">
              {DIAGNOSTICS_TEXT.growth}
            </Toggletip>
          </p>
          <ol className="diagnostics-growth" aria-label="Allocation growth">
            {growth.map((site, index) => (
              <li key={`${String(index)}-${site.where}`}>
                <code>{site.where}</code> +
                {formatBytes(site.size_diff_bytes ?? 0)}
              </li>
            ))}
          </ol>
        </>
      ) : null}
    </div>
  );
}

/** The Diagnostics section of the settings (TASK-180): the loop figures,
 * the stall threshold, the allocation trace and the memory report. */
export function Diagnostics() {
  const client = useQueryClient();
  const status = useQuery(diagnosticsQuery());
  const [wantMemory, setWantMemory] = useState(false);
  const memory = useQuery({ ...memoryReportQuery(), enabled: wantMemory });
  const [threshold, setThreshold] = useState<string | null>(null);
  const patch = useMutation({
    mutationFn: (body: DiagnosticsPatch) => api.patchDiagnostics(body),
    onSuccess: (data) => {
      client.setQueryData(keys.diagnostics, data);
      setThreshold(null);
    },
  });
  const data = status.data;
  const shown = threshold ?? (data ? String(data.loop.stall_seconds) : "");
  return (
    <fieldset aria-labelledby="diagnostics-legend">
      <legend id="diagnostics-legend">
        {SECTION.title}{" "}
        <Toggletip name={SECTION.title}>{SECTION.intro}</Toggletip>
      </legend>
      <ErrorMessage error={status.error} />
      <p role="status" aria-label="Loop status">
        {data
          ? loopLine(data.loop)
          : status.isPending
            ? "Reading the loop figures."
            : "The loop figures are not available."}{" "}
        <Toggletip name="Loop delay">{DIAGNOSTICS_TEXT.lag}</Toggletip>
      </p>
      {data?.database ? (
        <p role="status" aria-label="Database size">
          {databaseLine(data.database)}{" "}
          <Toggletip name="Database size">
            {DIAGNOSTICS_TEXT.database}
          </Toggletip>
        </p>
      ) : null}
      {data ? (
        <div className="diagnostics-controls">
          <label htmlFor="diagnostics-stall">
            Stall threshold in seconds{" "}
            <Toggletip name="Stall threshold">
              {DIAGNOSTICS_TEXT.stallSeconds}
            </Toggletip>
          </label>
          <input
            id="diagnostics-stall"
            aria-describedby="diagnostics-stall-help"
            type="number"
            min={0.5}
            max={60}
            step="0.5"
            value={shown}
            onChange={(e) => {
              setThreshold(e.target.value);
            }}
          />
          <button
            type="button"
            disabled={
              patch.isPending ||
              threshold == null ||
              !Number.isFinite(Number(threshold))
            }
            onClick={() => {
              patch.mutate({ stall_seconds: Number(threshold) });
            }}
          >
            Save threshold
          </button>
          <label className="checkbox">
            <input
              type="checkbox"
              aria-describedby="diagnostics-trace-help"
              checked={data.tracemalloc.enabled}
              disabled={patch.isPending}
              onChange={(e) => {
                patch.mutate({ tracemalloc: e.target.checked });
              }}
            />{" "}
            Trace allocations{" "}
            <Toggletip name="Trace allocations">
              {DIAGNOSTICS_TEXT.trace}
            </Toggletip>
          </label>
        </div>
      ) : null}
      {/* The hidden copies describe the controls for a screen reader. */}
      <span className="visually-hidden" id="diagnostics-stall-help">
        {DIAGNOSTICS_TEXT.stallSeconds}
      </span>
      <span className="visually-hidden" id="diagnostics-trace-help">
        {DIAGNOSTICS_TEXT.trace}
      </span>
      <ErrorMessage error={patch.error} />
      <button
        type="button"
        disabled={memory.isFetching}
        aria-busy={memory.isFetching}
        onClick={() => {
          if (wantMemory) void memory.refetch();
          else setWantMemory(true);
        }}
      >
        {memory.data ? "Read memory again" : "Read memory"}
      </button>
      <ErrorMessage error={memory.error} />
      {memory.data ? <MemoryView report={memory.data} /> : null}
    </fieldset>
  );
}
