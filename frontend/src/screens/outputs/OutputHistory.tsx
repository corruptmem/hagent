import { useInfiniteQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { outputHistoryQuery, type OutputState } from "../../api/outputs";
import { isInvocationId } from "../../api/invocationId";
import { ErrorMessage } from "../../components/ErrorMessage";
import { EmptyState, Loading, StatusChip } from "../../components/ui";
import { InvocationLink } from "../inspect/common";
import { when } from "../inspect/format";
import { isNumeric, valueText } from "./format";
import { Attributes } from "./Attributes";
import { ValueChart } from "./ValueChart";

/**
 * The write history of one output (TASK-111): a chart for a numeric output,
 * and always the list of writes, newest first. Each write links to the
 * invocation that wrote it. A shadow write has the mark "shadow". A live
 * write of the same value has the note "same value".
 */
export function OutputHistory({
  agentId,
  output,
  onClose,
}: {
  agentId: string;
  output: OutputState;
  onClose: () => void;
}) {
  const navigate = useNavigate();
  const history = useInfiniteQuery(outputHistoryQuery(agentId, output.key));
  const writes = history.data?.pages.flatMap((p) => p.items) ?? [];
  const title = output.name || output.key;
  return (
    <section className="output-history" aria-label={`History of ${title}`}>
      <div className="output-history-head">
        <h3>{title}</h3>
        <button type="button" className="link" onClick={onClose}>
          Close
        </button>
      </div>
      <ErrorMessage error={history.error} />
      {history.isPending ? (
        <Loading />
      ) : writes.length === 0 ? (
        <EmptyState>No writes yet.</EmptyState>
      ) : (
        <>
          {isNumeric(output) ? (
            <ValueChart
              writes={writes}
              unit={
                typeof output.spec.unit === "string" ? output.spec.unit : null
              }
              onOpen={(invocationId) => {
                void navigate({
                  to: "/agents/$agentId/invocations/$invocationId",
                  params: { agentId, invocationId },
                });
              }}
            />
          ) : null}
          <ol className="output-writes" aria-label="Writes">
            {writes.map((w) => (
              <li key={`${String(w.id)}-${w.written_at}`}>
                <span className="output-write-time">
                  {isInvocationId(w.invocation_id) ? (
                    <InvocationLink invocationId={w.invocation_id}>
                      {when(w.written_at)}
                    </InvocationLink>
                  ) : (
                    when(w.written_at)
                  )}
                </span>
                <span className="output-write-value">
                  {valueText(w.value, output)}
                </span>
                <Attributes write={w} />
                {w.shadow ? <StatusChip tone="info">shadow</StatusChip> : null}
                {!w.changed ? <span className="muted">same value</span> : null}
              </li>
            ))}
          </ol>
          {history.hasNextPage ? (
            <button
              type="button"
              disabled={history.isFetchingNextPage}
              onClick={() => {
                void history.fetchNextPage();
              }}
            >
              Load older writes
            </button>
          ) : null}
        </>
      )}
    </section>
  );
}
