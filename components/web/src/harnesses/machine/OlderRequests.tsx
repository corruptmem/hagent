/**
 * The open requests that no loaded entry of the chat holds (design-machine
 * section 18.5): the agent waits for them, so they show above the messages.
 */
import { useQuery } from "@tanstack/react-query";
import {
  machineChatApi,
  machineChatKeys,
  type MachineEntry,
} from "../../api/machineChat";
import { RequestCard } from "./RequestCard";

export function OlderRequests({
  agentId,
  entries,
}: {
  agentId: string;
  entries: MachineEntry[];
}) {
  const requests = useQuery({
    queryKey: machineChatKeys.requests(agentId),
    queryFn: () => machineChatApi.openRequests(agentId),
  });
  const loaded = new Set(
    entries.map((e) => (e.type === "request" ? e.id : null)),
  );
  const older = (requests.data ?? []).filter((r) => !loaded.has(r.id));
  if (older.length === 0) return null;
  return (
    <section className="machine-older-requests" aria-label="Older requests">
      {older.map((request) => (
        <RequestCard key={request.id} agentId={agentId} request={request} />
      ))}
    </section>
  );
}
