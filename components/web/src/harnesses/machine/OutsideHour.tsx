/**
 * One hour of the calls outside a turn (TASK-252): the model calls and the
 * HA calls without a trace context. Background code of the agent can make
 * tens of thousands of HA calls in one hour, so the app sends them as groups
 * of tool and target, in pages, and never as single rows.
 */
import { useInfiniteQuery } from "@tanstack/react-query";
import {
  getOutsideHaCalls,
  getOutsideModelCalls,
  machineOutsideKey,
  type MachineTrace,
  type OutsideHaGroup,
} from "../../api/machineTrace";
import type { MachineOutsideHour } from "../../api/machineChat";
import { ErrorMessage } from "../../components/ErrorMessage";
import { nameText } from "../../components/plainText";
import { Loading } from "../../components/ui";
import { clockTime, formatCount } from "../../screens/inspect/format";
import { TraceTimeline } from "./TraceTimeline";

export function OutsideHour({
  agentId,
  hour,
}: {
  agentId: string;
  hour: MachineOutsideHour;
}) {
  const models = useInfiniteQuery({
    queryKey: machineOutsideKey(agentId, hour.hour, "model"),
    queryFn: ({ pageParam, signal }) =>
      getOutsideModelCalls(agentId, hour.hour, pageParam, signal),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next_after ?? undefined,
    enabled: hour.model_calls > 0,
  });
  const ha = useInfiniteQuery({
    queryKey: machineOutsideKey(agentId, hour.hour, "ha"),
    queryFn: ({ pageParam, signal }) =>
      getOutsideHaCalls(agentId, hour.hour, pageParam, signal),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next_offset ?? undefined,
    enabled: hour.ha_calls > 0,
  });
  const records = (models.data?.pages ?? []).flatMap((p) => p.records);
  const groups = (ha.data?.pages ?? []).flatMap((p) => p.groups);
  const modelTotal = models.data?.pages[0]?.model_calls ?? hour.model_calls;
  const haTotal = ha.data?.pages[0]?.ha_calls ?? hour.ha_calls;
  // The model calls show as the records of a turn with no span.
  const trace: MachineTrace = {
    trace_id: "",
    turn: {
      trace_id: "",
      cause_text: "Outside a turn",
      started_at: hour.hour,
      ended_at: null,
      cost_usd: hour.cost_usd,
      model_calls: hour.model_calls,
      ha_calls: hour.ha_calls,
      errors: 0,
      text: null,
    },
    spans: [],
    span_count: 0,
    spans_omitted: 0,
    dropped: 0,
    sources: {},
    messages: {},
    messages_omitted: [],
    records,
  };
  return (
    <section className="machine-outside" aria-label="Outside a turn">
      <p className="meta">
        These calls came without a trace context, so they belong to no turn.
        Code that runs outside a turn can start its own turn: it sends a
        <code> traceparent</code> header with a new trace ID.
      </p>
      {hour.model_calls > 0 ? (
        <>
          <h4>{`Model calls (${formatCount(modelTotal)})`}</h4>
          <p className="meta">
            The app keeps no prompt or reply of a model call without a trace.
          </p>
          <ErrorMessage error={models.error} />
          {models.isPending ? <Loading /> : null}
          {records.length > 0 ? <TraceTimeline trace={trace} /> : null}
          {models.hasNextPage ? (
            <button
              type="button"
              className="link machine-older"
              disabled={models.isFetchingNextPage}
              onClick={() => {
                void models.fetchNextPage();
              }}
            >
              {models.isFetchingNextPage
                ? "Loading…"
                : `${formatCount(modelTotal - records.length)} more model calls`}
            </button>
          ) : null}
        </>
      ) : null}
      {hour.ha_calls > 0 ? (
        <>
          <h4>{`HA calls (${formatCount(haTotal)})`}</h4>
          <ErrorMessage error={ha.error} />
          {ha.isPending ? <Loading /> : null}
          {groups.length > 0 ? (
            <ul className="machine-outside-groups" aria-label="HA calls">
              {groups.map((group) => (
                <GroupRow key={`${group.tool} ${group.target}`} group={group} />
              ))}
            </ul>
          ) : null}
          {ha.hasNextPage ? (
            <button
              type="button"
              className="link machine-older"
              disabled={ha.isFetchingNextPage}
              onClick={() => {
                void ha.fetchNextPage();
              }}
            >
              {ha.isFetchingNextPage ? "Loading…" : "More HA calls"}
            </button>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

function GroupRow({ group }: { group: OutsideHaGroup }) {
  const times = [group.first_at, group.last_at]
    .filter((t): t is string => t !== null)
    .map(clockTime);
  const span =
    times.length === 2 && times[0] !== times[1]
      ? `${times[0] ?? ""} – ${times[1] ?? ""}`
      : (times[0] ?? "");
  return (
    <li>
      <span className="machine-turn-cause">
        <bdi>{nameText(group.tool)}</bdi>
        {group.target ? (
          <span className="meta">
            {" "}
            <bdi>{nameText(group.target)}</bdi>
          </span>
        ) : null}
      </span>
      {group.errors > 0 ? (
        <span className="machine-turn-errors">
          {`${formatCount(group.errors)} error${group.errors === 1 ? "" : "s"}`}
        </span>
      ) : null}
      <span className="machine-turn-facts">
        {`${formatCount(group.count)}× · ${span}`}
      </span>
    </li>
  );
}
