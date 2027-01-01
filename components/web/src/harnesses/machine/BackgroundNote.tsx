import { useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { machineStateQuery } from "../../api/machineState";
import { useMachineNav } from "./nav";

const INTERVAL = 10_000;

function subscribe(change: () => void) {
  document.addEventListener("visibilitychange", change);
  return () => {
    document.removeEventListener("visibilitychange", change);
  };
}

/** Share the open Status panel's reads. A hidden chat needs no values. */
export function BackgroundNote({
  agentId,
  idle,
}: {
  agentId: string;
  idle: boolean;
}) {
  const visible = useSyncExternalStore(subscribe, () => !document.hidden);
  const nav = useMachineNav();
  const state = useQuery({
    ...machineStateQuery(agentId),
    enabled: idle && visible,
    staleTime: INTERVAL,
    refetchInterval: INTERVAL,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const groups = state.data?.processes?.groups;
  const count = groups?.program_known === false ? 0 : groups?.commands.length;
  if (!idle || !count || state.isError || state.data?.state !== "running")
    return null;
  return (
    <div role="listitem" className="machine-row">
      <button
        type="button"
        className="link meta"
        onClick={() => {
          nav.open("status");
        }}
      >
        {count} {count === 1 ? "command is" : "commands are"} still running
      </button>
    </div>
  );
}
