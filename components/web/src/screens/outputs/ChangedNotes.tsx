import {
  useInfiniteQuery,
  useMutation,
  useQueryClient,
} from "@tanstack/react-query";
import { useState } from "react";
import {
  noteChangesQuery,
  noteKeys,
  restoreNote,
  type NoteChange,
} from "../../api/notes";
import { formatDate } from "../../components/dateTime";
import { ErrorMessage } from "../../components/ErrorMessage";
import { nameText, visible } from "../../components/plainText";
import { Loading, StatusChip } from "../../components/ui";

/**
 * The section "Notes the agent changed" (TASK-291): each change of a note of an
 * entity or a device, newest first, with the text before and after. A person can put
 * the text before the change back. The app reads the list only while the section is
 * open.
 */
export function ChangedNotes({ agentId }: { agentId: string }) {
  const [open, setOpen] = useState(false);
  const list = useInfiniteQuery({
    ...noteChangesQuery(agentId),
    enabled: open,
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <section
      className="machine-output-section"
      aria-label="Notes the agent changed"
    >
      <details
        onToggle={(event) => {
          setOpen(event.currentTarget.open);
        }}
      >
        <summary>
          <span className="machine-output-section-name">
            Notes the agent changed
          </span>
        </summary>
        <ErrorMessage error={list.error} />
        {!open ? null : list.isPending ? (
          <Loading />
        ) : items.length === 0 ? (
          list.isError ? null : (
            <p className="muted">The agent changed no note.</p>
          )
        ) : (
          <ul aria-label="Notes the agent changed">
            {items.map((item) => (
              <NoteRow key={item.id} agentId={agentId} item={item} />
            ))}
          </ul>
        )}
        {list.hasNextPage ? (
          <button
            type="button"
            className="link"
            disabled={list.isFetchingNextPage}
            onClick={() => {
              void list.fetchNextPage();
            }}
          >
            Show older changes
          </button>
        ) : null}
      </details>
    </section>
  );
}

/** Why a person cannot put the text back now, or null. */
function blocked({ status, now, before }: NoteChange): string | null {
  if (status !== "ok") return "This change did not succeed.";
  if (!now) return "The app cannot read the notes of Home Assistant now.";
  if (now.text === before) return "The note has the old text now.";
  return null;
}

function NoteRow({ agentId, item }: { agentId: string; item: NoteChange }) {
  const client = useQueryClient();
  const restore = useMutation({
    mutationFn: () => restoreNote(agentId, item.id, item.now?.version ?? ""),
    // Also after a refusal: the note then has a text that this list does not show.
    onSettled: () => client.invalidateQueries({ queryKey: noteKeys(agentId) }),
  });
  const reason = blocked(item);
  const who =
    item.by === "agent" ? "the agent" : (item.user_name ?? "a person");
  return (
    <li className="machine-output-row machine-note-change">
      <span className="machine-output-text">
        <code>{item.target}</code>
        <span className="machine-output-time">
          {formatDate(new Date(item.at), "dayMonth")} · {nameText(who, 60)}
        </span>
      </span>
      {item.status === "ok" ? null : (
        <StatusChip tone="error">
          {item.status === "error" ? "Failed" : "Not finished"}
        </StatusChip>
      )}
      <dl>
        <NoteText name="Before" text={item.before} />
        <NoteText name="After" text={item.after} />
        {/* Somebody changed the note again: say what a restore replaces. */}
        {item.now && item.now.text !== item.after ? (
          <NoteText name="Now" text={item.now.text} />
        ) : null}
      </dl>
      {reason === null ? (
        <button
          type="button"
          disabled={restore.isPending}
          aria-label={`Put the old note of ${item.target} back`}
          onClick={() => {
            restore.mutate();
          }}
        >
          {item.before ? "Put the old text back" : "Delete the note"}
        </button>
      ) : (
        <p className="muted">{reason}</p>
      )}
      <ErrorMessage error={restore.error} />
    </li>
  );
}

function NoteText({ name, text }: { name: string; text: string }) {
  return (
    <div>
      <dt>{name}</dt>
      <dd>{text ? visible(text) : <em>No note</em>}</dd>
    </div>
  );
}
