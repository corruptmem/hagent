/** The machine part of the /report panel (TASK-210.9, TASK-210.39). */
import type { HarnessScreenProps } from "../registry";
import { StateRecords } from "./StateRecords";
import { WebRequests } from "./WebRequests";

export default function ReportStates({ agentId }: HarnessScreenProps) {
  return (
    <>
      <section className="report-card" aria-labelledby="report-machine">
        <header className="report-card-head">
          <h2 id="report-machine">Machine</h2>
        </header>
        <StateRecords agentId={agentId} limit={50} />
      </section>
      <WebRequests agentId={agentId} />
    </>
  );
}
