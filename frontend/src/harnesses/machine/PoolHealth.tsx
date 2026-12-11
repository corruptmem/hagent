/**
 * The machine pool on the System health page (TASK-210.32): the disk limits
 * of the machines hold, or the cause and the next step.
 */
import { useQuery } from "@tanstack/react-query";
import { getMachinePool, machineChatKeys } from "../../api/machineChat";
import { ErrorMessage } from "../../components/ui";
import { HealthCard, StatusLine } from "../../screens/health/HealthCard";

const REFRESH_MS = 10_000;

export default function PoolHealth() {
  const { data, error } = useQuery({
    queryKey: machineChatKeys.pool,
    queryFn: getMachinePool,
    refetchInterval: REFRESH_MS,
  });
  if (!error && !data?.available) return null;
  return (
    <HealthCard title="Machine disks">
      <ErrorMessage error={error} />
      {data?.problems.map((p) => (
        <StatusLine key={p.code} tone="warning" label="Machine disk status">
          {p.message}
        </StatusLine>
      ))}
      {data?.problems.length === 0 ? (
        <StatusLine tone="success" label="Machine disk status">
          The disk limit of each machine holds.
        </StatusLine>
      ) : null}
    </HealthCard>
  );
}
