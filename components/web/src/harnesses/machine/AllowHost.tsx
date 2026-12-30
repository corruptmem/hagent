/**
 * The confirmation that adds one refused host to the egress allowlist
 * (TASK-293.8). It adds exactly `host:port`, through the normal save of the
 * definition.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { keys } from "../../api/queries";
import { ErrorMessage } from "../../components/ErrorMessage";
import { nameText } from "../../components/plainText";
import { Dialog } from "../../components/ui";
import { HOST_TEXT as TEXT } from "../../help";
import { entryOf, isAddress } from "./allowlist";
import { changeDefinition } from "./changeDefinition";
import { SettledButton } from "./SettledButton";

export function AllowHost({
  agentId,
  host,
  port,
  onClose,
}: {
  agentId: string;
  host: string;
  port: number;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const entry = entryOf(host, port);
  const save = useMutation({
    mutationFn: () =>
      changeDefinition(client, agentId, (d) => {
        const now = d.machine.egress ?? [];
        return now.includes(entry)
          ? d
          : { ...d, machine: { ...d.machine, egress: [...now, entry] } };
      }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: keys.agents });
      onClose();
    },
  });
  return (
    <Dialog
      label={TEXT.title}
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <SettledButton
            className="primary"
            disabled={save.isPending}
            aria-busy={save.isPending}
            onPress={() => {
              save.mutate();
            }}
          >
            {TEXT.confirm}
          </SettledButton>
        </>
      }
    >
      <p>{TEXT.what}</p>
      <p>
        <code>{nameText(entry, 300)}</code>
      </p>
      {isAddress(host) ? <p role="note">{TEXT.address}</p> : null}
      <ErrorMessage error={save.error} />
    </Dialog>
  );
}
