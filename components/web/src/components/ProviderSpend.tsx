import { useQuery } from "@tanstack/react-query";
import type { Provider } from "../api/types";
import { providerSpendQuery } from "../api/usage";
import { SETTINGS_SECTIONS as SECTION } from "../help";
import { formatUsd, when } from "../screens/inspect/format";
import { PROVIDER_NAMES } from "../screens/settings/model";
import { ErrorMessage } from "./ErrorMessage";
import { LazyDetails, StatusChip, TableWrap } from "./ui";

/** The spend that each provider reports next to the spend that the app
 * recorded, for each budget day (TASK-293.12). It counts all agents. The data
 * loads when the user opens it. */
export function ProviderSpend({ days }: { days: number }) {
  return (
    <LazyDetails summary="Provider spend by day">
      {() => <SpendTable days={days} />}
    </LazyDetails>
  );
}

function SpendTable({ days }: { days: number }) {
  const spend = useQuery(providerSpendQuery(days));
  if (spend.error) return <ErrorMessage error={spend.error} />;
  if (!spend.data) return null;
  const rows = spend.data.providers
    .flatMap((p) => p.days.map((d) => ({ ...d, ...p })))
    .sort((a, b) => b.day.localeCompare(a.day));
  if (rows.length === 0) {
    return <p className="muted">No provider spend in {days} days.</p>;
  }
  return (
    <>
      <p className="meta">{SECTION.providerSpend.intro}</p>
      <TableWrap>
        <table className="data" aria-label="Provider spend by day">
          <thead>
            <tr>
              <th scope="col">Day</th>
              <th scope="col">Provider</th>
              <th scope="col">Provider reports</th>
              <th scope="col">hagent recorded</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={`${row.day} ${row.provider}`}>
                <td>
                  {row.day}
                  {row.since && row.until ? (
                    <div className="muted">
                      {when(row.since)} to {when(row.until)}
                    </div>
                  ) : null}
                </td>
                <td>{PROVIDER_NAMES[row.provider as Provider]}</td>
                <td className="num">
                  {!row.compared
                    ? "not compared"
                    : row.provider_usd === null
                      ? "no data"
                      : formatUsd(row.provider_usd)}{" "}
                  {row.differs ? (
                    <StatusChip tone="warning">higher</StatusChip>
                  ) : null}
                </td>
                <td className="num">{formatUsd(row.recorded_usd)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>
    </>
  );
}
