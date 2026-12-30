import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { storageReportQuery } from "../api/queries";
import type { StorageReport as Report } from "../api/types";
import { formatDate } from "../components/dateTime";
import { formatBytes } from "../components/format";
import { nameText } from "../components/plainText";
import { ErrorMessage, Loading, TableWrap } from "../components/ui";
import { formatCount } from "./inspect/format";

const jobs: Record<string, string> = {
  agent_retention: "Agent data and rooms",
  record_retention: "Audit and chat",
  files: "Chat files",
  traces: "Traces",
  scheduler: "Scheduler",
  proposals: "Proposals",
  versions: "Machine versions",
};

function StorageView({ report }: { report: Report }) {
  return (
    <>
      <p>
        Database at {formatDate(report.now)}. Table sizes include indexes. Chat
        and room figures use byte counters. Room messages count toward the agent
        that created the room. Other agent figures use a sample that can miss
        some agents.
      </p>
      {report.partial ? (
        <p role="status">
          Some measurements are missing. The scan can reach its time limit, find
          too few records or find counters that are still updating.
        </p>
      ) : null}
      <TableWrap>
        <table className="data" aria-label="Retention jobs">
          <thead>
            <tr>
              <th scope="col">Cleanup</th>
              <th scope="col">Last run</th>
              <th scope="col">Deleted</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(report.retention).map(([job, run]) => {
              const counts = run
                ? Object.entries(run.deleted).filter(([, n]) => n > 0)
                : [];
              return (
                <tr key={job}>
                  <th scope="row">{jobs[job] ?? job}</th>
                  <td>
                    {run ? formatDate(run.finished_at) : "No run recorded"}
                  </td>
                  <td className="num">
                    {counts.length
                      ? counts.map(([kind, n]) => (
                          <div key={kind}>
                            {formatCount(n)} <code>{kind}</code>
                          </div>
                        ))
                      : run
                        ? "0"
                        : "—"}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </TableWrap>
      <TableWrap>
        <table className="data" aria-label="Database tables">
          <thead>
            <tr>
              <th scope="col">Table</th>
              <th scope="col">In use</th>
              <th scope="col">Largest agents</th>
            </tr>
          </thead>
          <tbody>
            {report.tables.map((table) => (
              <tr key={table.name}>
                <th scope="row">
                  <code>{table.name}</code>
                </th>
                <td className="num">
                  {table.used_bytes === null
                    ? "Not measured"
                    : formatBytes(table.used_bytes)}
                </td>
                <td>
                  {table.agents?.length
                    ? table.agents.map((agent) => (
                        <div key={agent.agent_id}>
                          <bdi title={agent.agent_id}>
                            {nameText(agent.name ?? agent.agent_id)}
                          </bdi>{" "}
                          {table.agent_source === "sample" ? "about " : ""}
                          {formatBytes(agent.bytes)}
                        </div>
                      ))
                    : table.by_agent && table.agents === null
                      ? "Not measured"
                      : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>
    </>
  );
}

/** Only an explicit request starts a scan, even on the live health page. */
export function StorageReport() {
  const [open, setOpen] = useState(false);
  const report = useQuery(storageReportQuery());
  return (
    <div>
      <button
        type="button"
        className="setting-action"
        disabled={report.isFetching}
        aria-busy={report.isFetching}
        onClick={() => {
          setOpen(true);
          void report.refetch();
        }}
      >
        {open ? "Refresh storage report" : "Show storage report"}
      </button>
      {open ? (
        <>
          <button
            type="button"
            className="link"
            onClick={() => {
              setOpen(false);
            }}
          >
            Hide storage report
          </button>
          {report.isFetching ? (
            <Loading text="Measuring storage…" />
          ) : report.error ? (
            <ErrorMessage error={report.error} />
          ) : report.data ? (
            <StorageView report={report.data} />
          ) : null}
        </>
      ) : null}
    </div>
  );
}
