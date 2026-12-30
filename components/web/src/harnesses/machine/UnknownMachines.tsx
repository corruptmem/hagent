/**
 * The machines that no agent has, on the System health page (TASK-292.8).
 * The app never deletes one by itself: a person deletes it or adopts it.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  adoptMachine,
  deleteMachine,
  getUnknownMachines,
  machineChatKeys,
  type UnknownMachine,
} from "../../api/machineChat";
import { keys } from "../../api/queries";
import { Dialog, ErrorMessage, StatusChip } from "../../components/ui";
import { UNKNOWN_MACHINES as TEXT } from "../../help";
import { HealthCard, StatusLine } from "../../screens/health/HealthCard";

const REFRESH_MS = 10_000;

export function UnknownMachines() {
  const { data, error } = useQuery({
    queryKey: machineChatKeys.unknown,
    queryFn: getUnknownMachines,
    refetchInterval: REFRESH_MS,
  });
  const [open, setOpen] = useState<{
    machine: UnknownMachine;
    action: "delete" | "adopt";
  } | null>(null);
  if (!error && !data?.machines.length) return null;
  return (
    <HealthCard title={TEXT.title}>
      <ErrorMessage error={error} />
      {data?.machines.length ? (
        <>
          <StatusLine tone="warning" label={TEXT.status}>
            {TEXT.intro(data.machines.length)}
          </StatusLine>
          <ul className="machine-permission-rows">
            {data.machines.map((machine) => (
              <li key={machine.name} className="machine-permission-row">
                <span className="machine-permission-name">
                  <code>{machine.name}</code>{" "}
                  <StatusChip
                    tone={machine.state === "running" ? "warning" : "neutral"}
                  >
                    {TEXT.state[machine.state]}
                  </StatusChip>
                  <span className="machine-permission-limit">
                    {TEXT.reason(machine)} {TEXT.versions(machine.versions)}
                  </span>
                </span>
                {machine.adoptable ? (
                  <button
                    type="button"
                    aria-label={TEXT.adoptLabel(machine.name)}
                    onClick={() => {
                      setOpen({ machine, action: "adopt" });
                    }}
                  >
                    {TEXT.adopt}
                  </button>
                ) : null}
                {machine.deletable ? (
                  <button
                    type="button"
                    className="danger"
                    aria-label={TEXT.deleteLabel(machine.name)}
                    onClick={() => {
                      setOpen({ machine, action: "delete" });
                    }}
                  >
                    {TEXT.delete}
                  </button>
                ) : null}
              </li>
            ))}
          </ul>
        </>
      ) : null}
      {open ? (
        <Confirm
          key={`${open.action} ${open.machine.name}`}
          machine={open.machine}
          action={open.action}
          onClose={() => {
            setOpen(null);
          }}
        />
      ) : null}
    </HealthCard>
  );
}

/** The confirmation of a delete or of an adopt. */
function Confirm({
  machine,
  action,
  onClose,
}: {
  machine: UnknownMachine;
  action: "delete" | "adopt";
  onClose: () => void;
}) {
  const client = useQueryClient();
  const [name, setName] = useState("");
  // An agent of the database has this machine: it keeps its name.
  const named = action === "adopt" && machine.agent === null;
  const run = useMutation({
    mutationFn: async () => {
      if (action === "delete") await deleteMachine(machine.name);
      else await adoptMachine(machine.name, named ? name.trim() : undefined);
    },
    onSuccess: onClose,
    onSettled: () =>
      Promise.all([
        client.invalidateQueries({ queryKey: machineChatKeys.unknown }),
        client.invalidateQueries({ queryKey: keys.agents }),
      ]),
  });
  const label =
    action === "delete"
      ? TEXT.deleteLabel(machine.name)
      : TEXT.adoptLabel(machine.name);
  return (
    <Dialog
      label={label}
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            {TEXT.cancel}
          </button>
          <button
            type="button"
            className={action === "delete" ? "danger" : "primary"}
            disabled={run.isPending || (named && !name.trim())}
            onClick={() => {
              run.mutate();
            }}
          >
            {action === "delete" ? TEXT.delete : TEXT.adopt}
          </button>
        </>
      }
    >
      <p>
        {action === "delete"
          ? TEXT.deleteText(machine)
          : TEXT.adoptText(machine)}
      </p>
      {named ? (
        <label>
          {TEXT.name}
          <input
            type="text"
            value={name}
            onChange={(event) => {
              setName(event.target.value);
            }}
          />
        </label>
      ) : null}
      <ErrorMessage error={run.error} />
    </Dialog>
  );
}
