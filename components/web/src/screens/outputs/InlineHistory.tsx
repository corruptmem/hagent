import { useInfiniteQuery } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import {
  changedHistoryQuery,
  type ChangedCall,
  type ChangeSource,
} from "../../api/changedEntities";
import { isInvocationId } from "../../api/invocationId";
import { outputHistoryQuery, type OutputState } from "../../api/outputs";
import { nameText } from "../../components/plainText";
import { ErrorMessage } from "../../components/ErrorMessage";
import { EmptyState, Loading, StatusChip } from "../../components/ui";
import { callResult, TIMELINE_CHANGES, validTime } from "./changedFormat";
import { InvocationLink } from "../inspect/common";
import { when } from "../inspect/format";
import { byUnit, isNumeric, valueText } from "./format";
import { ValueChart } from "./ValueChart";

/**
 * The inline history of one row of the /outputs panel (TASK-245). It opens
 * directly below the row.
 *
 * - A managed output with a numeric value: the chart only. Each point
 *   links to the invocation that wrote it. Values of another unit have
 *   their own chart (TASK-282).
 * - Another managed output: a short timeline of its last 10 changes in
 *   its newest 100 writes. When these writes only confirm the value, a
 *   note says so.
 * - An entity that the agent changed: its calls, newest first, 10 for each
 *   page, with the service, a short text of the data, the time, the result
 *   and the HA context ID.
 */

function Head({ title, onClose }: { title: string; onClose: () => void }) {
  return (
    <div className="inline-history-head">
      <span className="inline-history-title">{nameText(title, 120)}</span>
      <button type="button" className="link" onClick={onClose}>
        Close
      </button>
    </div>
  );
}

function Time({ at, invocationId }: { at: string; invocationId: unknown }) {
  // A bad time throws in the date format, so it shows as a word.
  const text = validTime(at) ? when(at) : "unknown time";
  return isInvocationId(invocationId) ? (
    <InvocationLink invocationId={invocationId}>{text}</InvocationLink>
  ) : (
    <>{text}</>
  );
}

export function InlineOutputHistory({
  agentId,
  output,
  onClose,
}: {
  agentId: string;
  output: OutputState;
  onClose: () => void;
}) {
  const navigate = useNavigate();
  // The first page only: the newest 100 writes.
  const history = useInfiniteQuery(outputHistoryQuery(agentId, output.key));
  const writes = history.data?.pages[0]?.items ?? [];
  const title = output.name || output.key;
  const numeric = isNumeric(output);
  const changes = writes.filter((w) => w.changed).slice(0, TIMELINE_CHANGES);
  return (
    <section className="inline-history" aria-label={`History of ${title}`}>
      <Head title={title} onClose={onClose} />
      <ErrorMessage error={history.error} />
      {history.isPending ? (
        <Loading />
      ) : writes.length === 0 ? (
        <EmptyState>No writes yet.</EmptyState>
      ) : numeric ? (
        byUnit(writes).map(({ unit, parts }, _, all) => (
          <ValueChart
            key={unit === undefined ? "not recorded" : `unit ${unit ?? ""}`}
            parts={parts}
            unit={unit}
            caption={all.length > 1 || unit !== null}
            onOpen={(invocationId) => {
              void navigate({
                to: "/agents/$agentId/invocations/$invocationId",
                params: { agentId, invocationId },
              });
            }}
          />
        ))
      ) : changes.length === 0 ? (
        <EmptyState>
          No change in the last {String(writes.length)} writes. The agent
          confirmed the value
          {output.platform === "device_tracker"
            ? null
            : ` ${nameText(valueText(writes[0]?.value ?? null, output, writes[0]?.unit ?? null), 80)}`}
          .
        </EmptyState>
      ) : (
        <ol className="inline-timeline" aria-label="Last changes">
          {changes.map((w) => (
            <li key={`${String(w.id)}-${w.written_at}`}>
              <span className="inline-timeline-time">
                <Time at={w.written_at} invocationId={w.invocation_id} />
              </span>
              <span className="inline-timeline-value">
                {nameText(valueText(w.value, output, w.unit ?? null), 80)}
              </span>
              {w.shadow ? <StatusChip tone="info">shadow</StatusChip> : null}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

function CallRow({ call }: { call: ChangedCall }) {
  const [result, tone] = callResult(call);
  return (
    <li>
      <span className="inline-timeline-time">
        <Time at={call.at} invocationId={call.invocation_id} />
      </span>
      <span className="inline-timeline-value">
        {nameText(call.service, 80)}
        {call.summary ? (
          <span className="muted"> · {nameText(call.summary, 160)}</span>
        ) : null}
      </span>
      <StatusChip tone={tone}>{result}</StatusChip>
      {call.error ? (
        <span className="inline-timeline-note">
          {nameText(call.error, 160)}
        </span>
      ) : null}
      {call.context_id ? (
        <span className="inline-timeline-note">
          Context <code>{call.context_id}</code>
        </span>
      ) : null}
    </li>
  );
}

export function ChangedHistory({
  agentId,
  target,
  source,
  title,
  onClose,
}: {
  agentId: string;
  target: string;
  source: ChangeSource;
  title: string;
  onClose: () => void;
}) {
  const history = useInfiniteQuery(
    changedHistoryQuery(agentId, target, source),
  );
  const calls = history.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section className="inline-history" aria-label={`History of ${title}`}>
      <Head title={title} onClose={onClose} />
      <ErrorMessage error={history.error} />
      {history.isPending ? (
        <Loading />
      ) : (
        <>
          {calls.length > 0 ? (
            <ol className="inline-timeline" aria-label="Calls">
              {calls.map((c) => (
                <CallRow key={`${c.source}-${String(c.id)}`} call={c} />
              ))}
            </ol>
          ) : history.hasNextPage ? (
            // The app stopped at its scan bound before it found a call.
            <EmptyState>
              No calls in the newest rows that the app read.
            </EmptyState>
          ) : (
            <EmptyState>No calls of the agent.</EmptyState>
          )}
          {history.hasNextPage ? (
            <button
              type="button"
              disabled={history.isFetchingNextPage}
              onClick={() => {
                void history.fetchNextPage();
              }}
            >
              Load older calls
            </button>
          ) : null}
        </>
      )}
    </section>
  );
}
