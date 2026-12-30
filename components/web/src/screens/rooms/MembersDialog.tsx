import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { useRef, useState } from "react";
import { agentsQuery } from "../../api/queries";
import {
  roomKeys,
  roomsApi,
  storeRoom,
  type Hears,
  type Room,
  type RoomMember,
} from "../../api/rooms";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Dialog, StatusChip } from "../../components/ui";
import { ROOMS_TEXT } from "../../help";
import { agentName } from "./names";

/** The agents of a room: add one, remove one, and what each one reads. */
export function MembersDialog({
  room,
  onClose,
}: {
  room: Room;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const [confirm, setConfirm] = useState(false);
  const removeRoom = useMutation({
    mutationFn: () => roomsApi.delete(room.id),
    onSuccess: async () => {
      client.setQueryData(roomKeys.one(room.id), null);
      client.removeQueries({ queryKey: roomKeys.messages(room.id) });
      void client.invalidateQueries({ queryKey: roomKeys.list });
      await navigate({ to: "/agents" });
    },
  });
  const agents = useQuery(agentsQuery());
  const [said, setSaid] = useState("");
  const status = useRef<HTMLParagraphElement>(null);
  const change = useMutation({
    mutationFn: ({ id, add }: { id: string; name: string; add: boolean }) =>
      add ? roomsApi.add(room.id, id) : roomsApi.remove(room.id, id),
    onMutate: () => {
      setSaid("");
    },
    onSuccess: (after, { name, add }) => {
      storeRoom(client, after);
      setSaid(add ? ROOMS_TEXT.granted(name) : ROOMS_TEXT.removed(name));
      // The button of the row is gone: keep the focus in the dialog.
      status.current?.focus();
    },
  });
  const inside = new Set(room.members.map((m) => m.agent_id));
  const others = (agents.data ?? [])
    .filter((a) => !a.parent_agent_id && !inside.has(a.id))
    .sort((a, b) => a.name.localeCompare(b.name));
  return (
    <Dialog
      label={ROOMS_TEXT.members}
      onClose={onClose}
      actions={
        <>
          <button
            type="button"
            className="danger"
            disabled={removeRoom.isPending || change.isPending}
            onClick={() => {
              if (confirm) removeRoom.mutate();
              else setConfirm(true);
            }}
          >
            {confirm ? ROOMS_TEXT.permanent : ROOMS_TEXT.delete}
          </button>
          <button type="button" onClick={onClose}>
            Close
          </button>
        </>
      }
    >
      {confirm ? <p role="alert">{ROOMS_TEXT.deleteWarning}</p> : null}
      <ErrorMessage error={removeRoom.error ?? change.error ?? agents.error} />
      <p ref={status} className="room-said" role="status" tabIndex={-1}>
        {said}
      </p>
      {room.members.length === 0 ? (
        <p className="meta">{ROOMS_TEXT.empty}</p>
      ) : (
        <ul className="room-agents" aria-label={ROOMS_TEXT.members}>
          {room.members.map((m) => {
            const name = agentName(m.name);
            return (
              <li key={m.agent_id}>
                <span className="room-agent-name">
                  {name}
                  {m.enabled ? null : <StatusChip>{ROOMS_TEXT.off}</StatusChip>}
                  {m.added_by === "agent" ? (
                    <span className="meta">{ROOMS_TEXT.byAgent}</span>
                  ) : null}
                </span>
                <HearsSetting roomId={room.id} member={m} onSaid={setSaid} />
                <button
                  type="button"
                  className="small"
                  aria-label={ROOMS_TEXT.removeOne(name)}
                  disabled={change.isPending}
                  onClick={() => {
                    change.mutate({ id: m.agent_id, name, add: false });
                  }}
                >
                  Remove
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {others.length > 0 ? (
        <>
          <h3>{ROOMS_TEXT.add}</h3>
          <ul className="room-agents" aria-label={ROOMS_TEXT.add}>
            {others.map((a) => {
              const name = agentName(a.name);
              return (
                <li key={a.id}>
                  <span className="room-agent-name">{name}</span>
                  <button
                    type="button"
                    className="small"
                    aria-label={ROOMS_TEXT.addOne(name)}
                    disabled={change.isPending}
                    onClick={() => {
                      change.mutate({ id: a.id, name, add: true });
                    }}
                  >
                    Add
                  </button>
                </li>
              );
            })}
          </ul>
        </>
      ) : null}
    </Dialog>
  );
}

/** Every message, or only when tagged (TASK-276.2). It saves on a change. */
function HearsSetting({
  roomId,
  member,
  onSaid,
}: {
  roomId: string;
  member: RoomMember;
  onSaid: (text: string) => void;
}) {
  const client = useQueryClient();
  const name = agentName(member.name);
  const change = useMutation({
    // One after the other, so that the last choice wins.
    scope: { id: `hears-${roomId}` },
    mutationFn: (hears: Hears) =>
      roomsApi.hears(roomId, member.agent_id, hears),
    onMutate: () => {
      onSaid("");
    },
    onSuccess: (after, hears) => {
      storeRoom(client, after);
      onSaid(ROOMS_TEXT.hearsNow[hears](name));
    },
  });
  // An app from before TASK-276.
  if (member.hears === undefined) return null;
  // An older program gets only its tags.
  if (!member.can_hear)
    return <span className="meta">{ROOMS_TEXT.hears.mentions}</span>;
  return (
    <>
      <select
        aria-label={ROOMS_TEXT.hearsLabel(name)}
        aria-busy={change.isPending}
        value={change.isPending ? change.variables : member.hears}
        onChange={(e) => {
          change.mutate(e.target.value as Hears);
        }}
      >
        <option value="all">{ROOMS_TEXT.hears.all}</option>
        <option value="mentions">{ROOMS_TEXT.hears.mentions}</option>
      </select>
      <ErrorMessage error={change.error} />
    </>
  );
}
