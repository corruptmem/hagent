import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  machineStateKey,
  stopCommand,
  type ProcessGroup,
} from "../../../api/machineState";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { formatPercent, formatSize, formatDuration } from "../amounts";
import { SettledButton } from "../SettledButton";

export function ProcessEntry({
  agentId,
  entry,
  quiet,
  service,
  stop,
}: {
  agentId: string;
  entry: ProcessGroup;
  quiet?: boolean;
  service?: boolean;
  stop?: boolean;
}) {
  const [ask, setAsk] = useState(false);
  const client = useQueryClient();
  const end = useMutation({
    mutationFn: () => stopCommand(agentId, entry),
    onSettled: () =>
      client.invalidateQueries({ queryKey: machineStateKey(agentId) }),
  });
  const title = nameText(entry.description ?? entry.title, 100);
  return (
    <details
      className={quiet ? "machine-job meta" : "machine-job"}
      onToggle={(event) => {
        if (!event.currentTarget.open) setAsk(false);
      }}
    >
      <summary>
        <span className="machine-job-name">{title}</span>
        <span className="meta machine-job-cost">
          {service ? "Running · " : null}
          {!quiet && entry.age !== null
            ? formatDuration(entry.age) + " · "
            : null}
          {entry.cpu === null ? "–" : formatPercent(entry.cpu)} CPU ·{" "}
          {formatSize(entry.memory)}
        </span>
      </summary>
      {entry.description ? (
        <div className="meta">{nameText(entry.title, 255)}</div>
      ) : null}
      {entry.items.map((p) => (
        <div key={p.pid} className="machine-job-process">
          <span className="meta">PID {p.pid}</span>{" "}
          <code>{nameText(p.command, 300)}</code>
        </div>
      ))}
      {stop ? (
        ask ? (
          <div className="machine-ask" role="group">
            <p>Stop {title} and its children? Unsaved work can be lost.</p>
            <SettledButton
              className="danger"
              disabled={end.isPending}
              onPress={() => {
                end.mutate();
              }}
            >
              Stop now
            </SettledButton>
            <button
              type="button"
              autoFocus
              disabled={end.isPending}
              onClick={() => {
                setAsk(false);
              }}
            >
              Cancel
            </button>
          </div>
        ) : (
          <button
            type="button"
            onClick={() => {
              setAsk(true);
            }}
          >
            Stop command
          </button>
        )
      ) : null}
      <ErrorMessage error={end.error} />
    </details>
  );
}
