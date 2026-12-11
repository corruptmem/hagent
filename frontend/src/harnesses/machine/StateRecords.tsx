/**
 * The state records of the machine (TASK-210.9): each start, stop, crash and
 * OOM kill, with its cause. The status panel and the Report tab show them.
 */
import { useQuery } from "@tanstack/react-query";
import {
  machineRecordsQuery,
  type MachineStateRecord,
} from "../../api/machineState";
import { formatDate } from "../../components/dateTime";
import { ErrorMessage } from "../../components/ErrorMessage";
import { nameText } from "../../components/plainText";
import { Loading } from "../../components/ui";

const KIND: Record<MachineStateRecord["kind"], string> = {
  start: "Started",
  stop: "Stopped",
  crash: "Crashed",
  oom: "Out of memory",
};
const TONE: Record<MachineStateRecord["kind"], string> = {
  start: "ok",
  stop: "off",
  crash: "bad",
  oom: "bad",
};

/** The time of a record, or the range when the app did not see the change. */
const timeOf = (r: MachineStateRecord) =>
  r.after === null
    ? formatDate(r.at)
    : `between ${formatDate(r.after)} and ${formatDate(r.at)}`;

export function StateRecords({
  agentId,
  limit,
}: {
  agentId: string;
  limit: number;
}) {
  const records = useQuery(machineRecordsQuery(agentId, limit));
  if (!records.data)
    return records.error ? <ErrorMessage error={records.error} /> : <Loading />;
  if (records.data.items.length === 0)
    return <p className="meta">No start or stop yet.</p>;
  return (
    <ul className="machine-rows machine-states" aria-label="Machine changes">
      {records.data.items.map((r) => (
        <li key={r.id}>
          <span className="machine-dot" data-tone={TONE[r.kind]} />
          <div>
            <strong>{KIND[r.kind]}</strong>
            <p className="meta">{nameText(r.reason)}</p>
          </div>
          <time className="meta" dateTime={r.at}>
            {timeOf(r)}
          </time>
        </li>
      ))}
    </ul>
  );
}
