import { useQuery } from "@tanstack/react-query";
import {
  machineChatApi,
  machineChatKeys,
  type MachineInboxItem,
} from "../../../api/machineChat";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { EmptyState, Loading, StatusChip } from "../../../components/ui";
import { chatTime } from "../../../screens/inspect/format";
import type { PanelProps } from "./registry";

const STATE: Record<
  MachineInboxItem["state"],
  { label: string; tone: "info" | "neutral" | "success" | "warning" | "error" }
> = {
  queued: { label: "Waiting", tone: "info" },
  leased: { label: "Working", tone: "info" },
  acked: { label: "Done", tone: "success" },
  expired: { label: "Expired", tone: "neutral" },
  failed: { label: "Failed", tone: "error" },
};

/** The items of the inbox, newest first. */
export default function InboxPanel({ agentId }: PanelProps) {
  const { data, error } = useQuery({
    queryKey: machineChatKeys.inbox(agentId),
    queryFn: () => machineChatApi.inbox(agentId),
  });
  if (error) return <ErrorMessage error={error} />;
  if (!data) return <Loading />;
  if (data.length === 0) return <EmptyState>The inbox is empty.</EmptyState>;
  return (
    <ul className="machine-rows" aria-label="Inbox items">
      {data.map((item) => (
        <li key={item.id}>
          <div className="machine-rows-head">
            <strong>{item.cause_text}</strong>
            <StatusChip tone={STATE[item.state].tone}>
              {STATE[item.state].label}
            </StatusChip>
            <time className="meta" dateTime={item.created_at}>
              {chatTime(item.created_at)}
            </time>
          </div>
          {typeof item.data.text === "string" && item.data.text ? (
            <p>{item.data.text}</p>
          ) : null}
        </li>
      ))}
    </ul>
  );
}
