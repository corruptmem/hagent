/**
 * The button that sends a failed inbox item again (TASK-293.7): in the chat below
 * a message that the agent did not take, and in the /inbox panel. The app sends
 * each item again one time, so the button goes after it.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { machineChatApi, machineChatKeys } from "../../api/machineChat";
import { ErrorMessage } from "../../components/ErrorMessage";

export function SendAgain({
  agentId,
  itemId,
  text,
}: {
  agentId: string;
  itemId: string;
  /** The text of the item, for the name of the button. */
  text: string;
}) {
  const client = useQueryClient();
  const send = useMutation({
    mutationFn: () => machineChatApi.resendItem(agentId, itemId),
    onSettled: () =>
      client.invalidateQueries({ queryKey: machineChatKeys.agent(agentId) }),
  });
  return (
    <div className="machine-ask">
      <button
        type="button"
        aria-label={`Send again: ${text.slice(0, 80)}`}
        disabled={send.isPending || send.isSuccess}
        onClick={() => {
          send.mutate();
        }}
      >
        Send again
      </button>
      <ErrorMessage error={send.error} />
    </div>
  );
}
