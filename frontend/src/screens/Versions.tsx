import { useQuery } from "@tanstack/react-query";
import { Intro } from "../components/helpText";
import {
  createColumnHelper,
  tableFeatures,
  useTable,
} from "@tanstack/react-table";
import { useMemo, useState } from "react";
import { diffQuery, versionQuery, versionsQuery } from "../api/queries";
import type { VersionSummary } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import { EmptyState, Loading, TableWrap } from "../components/ui";
import { Readable, ShowRaw } from "../components/ShowRaw";
import { formatDate } from "../components/dateTime";

const features = tableFeatures({});
const column = createColumnHelper<typeof features, VersionSummary>();

/** The versions of an agent: list, view and compare. */
export function Versions({ agentId }: { agentId: string }) {
  const versions = useQuery(versionsQuery(agentId));
  const [from, setFrom] = useState<number | null>(null);
  const [to, setTo] = useState<number | null>(null);
  const [viewing, setViewing] = useState<number | null>(null);

  const list = versions.data ?? [];
  const latest = list[0]?.version ?? 0;
  const fromVersion = from ?? list[1]?.version ?? latest;
  const toVersion = to ?? latest;

  const diff = useQuery({
    ...diffQuery(agentId, fromVersion, toVersion),
    enabled: list.length > 1 && fromVersion !== toVersion,
  });
  const viewed = useQuery({
    ...versionQuery(agentId, viewing ?? 0),
    enabled: viewing !== null,
  });
  // Stable columns keep the cell elements mounted between renders.
  const columns = useMemo(
    () =>
      column.columns([
        column.accessor("version", { header: "Version" }),
        column.accessor("change", {
          header: "Change",
          cell: (info) => {
            const v = info.row.original;
            if (v.change === "restore")
              return `restore of version ${v.source_version ?? "?"}`;
            if (v.change === "copy")
              return `copy of ${v.source_agent_id ?? "?"} v${v.source_version ?? "?"}`;
            if (v.note)
              return (
                <>
                  {v.change}
                  <div className="muted">{v.note}</div>
                </>
              );
            return v.change;
          },
        }),
        column.accessor("created_at", {
          header: "Time",
          cell: (info) => formatDate(info.getValue()),
        }),
        column.display({
          id: "compare",
          header: "Compare",
          cell: (info) => {
            const v = info.row.original.version;
            return (
              <span className="actions">
                <label>
                  <input
                    type="radio"
                    name="from"
                    aria-label={`From version ${v}`}
                    checked={fromVersion === v}
                    onChange={() => {
                      setFrom(v);
                    }}
                  />
                  from
                </label>
                <label>
                  <input
                    type="radio"
                    name="to"
                    aria-label={`To version ${v}`}
                    checked={toVersion === v}
                    onChange={() => {
                      setTo(v);
                    }}
                  />
                  to
                </label>
              </span>
            );
          },
        }),
        column.display({
          id: "actions",
          header: "",
          cell: (info) => {
            const v = info.row.original.version;
            return (
              <span className="actions">
                <button
                  type="button"
                  onClick={() => {
                    setViewing(viewing === v ? null : v);
                  }}
                >
                  {viewing === v ? "Hide" : "View"}
                </button>
                {v === latest ? <span className="muted">current</span> : null}
              </span>
            );
          },
        }),
      ]),
    [fromVersion, toVersion, viewing, latest],
  );
  const table = useTable({ features, columns, data: list });

  if (versions.error) return <ErrorMessage error={versions.error} />;
  if (versions.isPending) return <Loading />;

  return (
    <section className="versions">
      <Intro id="versions" />
      <TableWrap>
        <table className="data">
          <thead>
            {table.getHeaderGroups().map((group) => (
              <tr key={group.id}>
                {group.headers.map((header) => (
                  <th key={header.id}>
                    <table.FlexRender header={header} />
                  </th>
                ))}
              </tr>
            ))}
          </thead>
          <tbody>
            {table.getRowModel().rows.map((row) => (
              <tr key={row.id}>
                {row.getAllCells().map((cell) => (
                  <td key={cell.id}>
                    <table.FlexRender cell={cell} />
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>

      {viewing !== null ? (
        <div className="panel">
          <h3>Version {viewing}</h3>
          <ErrorMessage error={viewed.error} />
          {viewed.data ? (
            <ShowRaw
              label={`Definition of version ${viewing}`}
              value={viewed.data.definition}
            />
          ) : null}
        </div>
      ) : null}

      <div className="panel">
        <h3>
          Changes from version {fromVersion} to version {toVersion}
        </h3>
        {list.length < 2 ? (
          <EmptyState>There is only one version.</EmptyState>
        ) : fromVersion === toVersion ? (
          <p className="muted">Select two different versions.</p>
        ) : diff.error ? (
          <ErrorMessage error={diff.error} />
        ) : !diff.data ? (
          <Loading />
        ) : diff.data.changes.length === 0 ? (
          <p className="muted">The definitions are equal.</p>
        ) : (
          <TableWrap>
            <table className="data diff" aria-label="Changes">
              <thead>
                <tr>
                  <th>Field</th>
                  <th>Version {diff.data.from}</th>
                  <th>Version {diff.data.to}</th>
                </tr>
              </thead>
              <tbody>
                {diff.data.changes.map((change) => (
                  <tr key={change.path}>
                    <td>
                      <code>{change.path}</code>
                    </td>
                    <td>
                      <div className="old">
                        <Readable value={change.old} />
                      </div>
                    </td>
                    <td>
                      <div className="new">
                        <Readable value={change.new} />
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        )}
      </div>
    </section>
  );
}
