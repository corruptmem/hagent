import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { machineChatApi, machineChatKeys } from "../../../api/machineChat";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { EmptyState, Loading, StatusChip } from "../../../components/ui";
import { chatTime, formatUsd } from "../../../screens/inspect/format";
import { useMachineNav } from "../nav";
import type { PanelProps } from "./registry";

const count = (n: number, one: string) =>
  `${String(n)} ${one}${n === 1 ? "" : "s"}`;

/** The turns of the agent, newest first. The chat can mark one turn. */
export default function TracePanel({ agentId }: PanelProps) {
  const { trace } = useMachineNav();
  const marked = useRef<HTMLLIElement>(null);
  const { data, error } = useQuery({
    queryKey: machineChatKeys.turns(agentId),
    queryFn: () => machineChatApi.turns(agentId),
  });
  useEffect(() => {
    marked.current?.scrollIntoView({ block: "nearest" });
  }, [trace, data]);
  if (error) return <ErrorMessage error={error} />;
  if (!data) return <Loading />;
  if (data.length === 0) return <EmptyState>No turns yet.</EmptyState>;
  return (
    <ul className="machine-rows" aria-label="Turns">
      {data.map((turn) => (
        <li
          key={turn.trace_id}
          ref={turn.trace_id === trace ? marked : undefined}
          aria-current={turn.trace_id === trace ? "true" : undefined}
        >
          <div className="machine-rows-head">
            <strong>{turn.cause_text}</strong>
            {turn.errors > 0 ? (
              <StatusChip tone="error">
                {count(turn.errors, "error")}
              </StatusChip>
            ) : null}
            {turn.started_at ? (
              <time className="meta" dateTime={turn.started_at}>
                {chatTime(turn.started_at)}
              </time>
            ) : null}
          </div>
          {turn.text ? <p>{turn.text}</p> : null}
          <p className="meta">
            {[
              turn.cost_usd === null ? null : formatUsd(turn.cost_usd),
              turn.model_calls ? count(turn.model_calls, "model call") : null,
              turn.ha_calls > 0 ? count(turn.ha_calls, "HA call") : null,
            ]
              .filter(Boolean)
              .join(" · ")}
          </p>
        </li>
      ))}
    </ul>
  );
}
