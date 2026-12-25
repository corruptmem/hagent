import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useId, useState } from "react";
import { roomsApi, storeRoom } from "../../api/rooms";
import type { AgentSummary } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Dialog } from "../../components/ui";
import { ROOMS_TEXT } from "../../help";
import { agentName } from "./names";

/** Make a room with a name and its first agents, then open it. */
export function NewRoomDialog({
  agents,
  onClose,
}: {
  /** All agents. The dialog leaves out the sub-agents: they use no room. */
  agents: AgentSummary[];
  onClose: () => void;
}) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const form = useId();
  const [name, setName] = useState("");
  const [chosen, setChosen] = useState<string[]>([]);
  const create = useMutation({
    mutationFn: () => roomsApi.create(name.trim(), chosen),
    onSuccess: async (room) => {
      // The room screen reads its room from the list.
      storeRoom(client, room);
      onClose();
      await navigate({ to: "/rooms/$roomId", params: { roomId: room.id } });
    },
  });
  const sorted = agents
    .filter((a) => !a.parent_agent_id)
    .sort((a, b) => a.name.localeCompare(b.name));
  return (
    <Dialog
      label={ROOMS_TEXT.create}
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button
            type="submit"
            form={form}
            className="primary"
            disabled={!name.trim() || create.isPending}
            aria-busy={create.isPending}
          >
            Create room
          </button>
        </>
      }
    >
      <form
        id={form}
        className="room-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (name.trim() && !create.isPending) create.mutate();
        }}
      >
        <ErrorMessage error={create.error} />
        <div className="field">
          <label htmlFor={`${form}-name`}>{ROOMS_TEXT.nameLabel}</label>
          <input
            id={`${form}-name`}
            type="text"
            value={name}
            maxLength={120}
            autoComplete="off"
            onChange={(e) => {
              setName(e.target.value);
            }}
          />
        </div>
        <h3>{ROOMS_TEXT.agentsLabel}</h3>
        {sorted.length === 0 ? (
          <p className="meta">{ROOMS_TEXT.noAgents}</p>
        ) : (
          <ul className="room-agents">
            {sorted.map((agent) => (
              <li key={agent.id}>
                <label>
                  <input
                    type="checkbox"
                    checked={chosen.includes(agent.id)}
                    onChange={(e) => {
                      setChosen(
                        e.target.checked
                          ? [...chosen, agent.id]
                          : chosen.filter((id) => id !== agent.id),
                      );
                    }}
                  />
                  <span>{agentName(agent.name)}</span>
                </label>
              </li>
            ))}
          </ul>
        )}
        <p className="meta room-note" role="status">
          {chosen.length > 1 ? ROOMS_TEXT.grantNew : ""}
        </p>
      </form>
    </Dialog>
  );
}
