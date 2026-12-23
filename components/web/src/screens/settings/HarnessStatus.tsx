import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { keys } from "../../api/queries";
import type { HarnessDescriptor } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { StatusChip } from "../../components/ui";

/**
 * The availability of an agent type (TASK-210.10). The app checks each
 * agent type at start. An unavailable type shows its reason and a "Check
 * again" action. An available type shows nothing.
 */
export function HarnessStatus({ harness }: { harness: HarnessDescriptor }) {
  const client = useQueryClient();
  const check = useMutation({
    mutationFn: () => api.checkHarness(harness.kind),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: keys.harnesses });
    },
  });
  if (harness.available) return null;
  return (
    <div className="harness-status" role="status">
      <div className="harness-status-line">
        <StatusChip tone="warning">Unavailable</StatusChip>
        <span className="harness-status-reason">
          {harness.unavailable_reason ?? "No reason given."}
        </span>
      </div>
      <button
        type="button"
        disabled={check.isPending}
        onClick={() => {
          check.mutate();
        }}
      >
        {check.isPending ? "Checking…" : "Check again"}
      </button>
      <ErrorMessage error={check.error} />
    </div>
  );
}
