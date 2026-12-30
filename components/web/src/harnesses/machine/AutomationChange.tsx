/**
 * The new or changed automation of a request (TASK-290, design-machine section
 * 5.16). The operator sees the difference in YAML and what the new content
 * names, then approves or denies it.
 *
 * HA runs an automation with full rights, so the scope of the agent is no limit
 * for the content. The card says so and does not claim a check. An approval
 * names the digest of the content that the card shows. The app writes this
 * content, or nothing.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  machineChatApi,
  machineChatKeys,
  type AutomationChangeRequest,
  type AutomationContent,
} from "../../api/machineChat";
import { pinKeys } from "../../api/pins";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Loading } from "../../components/ui";

interface Props {
  agentId: string;
  request: AutomationChangeRequest;
}

function useContent({ agentId, request }: Props, enabled: boolean) {
  return useQuery({
    queryKey: machineChatKeys.automation(agentId, request.id),
    queryFn: () => machineChatApi.automationContent(agentId, request.id),
    enabled,
  });
}

const NAMES = [
  ["services", "Services"],
  ["entities", "Entities"],
  ["devices", "Devices"],
  ["areas", "Areas"],
  ["floors", "Floors"],
  ["labels", "Labels"],
] as const;

/** What the new content names. */
function Names({ names }: { names: AutomationContent["names"] }) {
  const rows = NAMES.filter(([key]) => names[key].length > 0);
  return (
    <ul className="agent-card-names" aria-label="Names in the automation">
      {rows.map(([key, label]) => (
        <li key={key}>
          {label}: {names[key].join(", ")}
        </li>
      ))}
      {names.blueprint ? (
        <li>Blueprint: {names.blueprint} (its content is not shown here)</li>
      ) : null}
      {names.templates ? (
        <li>Templates: they can use more entities than this list names</li>
      ) : null}
      {rows.length || names.blueprint || names.templates ? null : (
        <li>No entity and no service</li>
      )}
    </ul>
  );
}

const LINE = { "+": "new", "-": "old", " ": "same", "@": "gap" } as const;

function Content({ content }: { content: AutomationContent }) {
  return (
    <>
      <pre
        className="diff agent-card-diff"
        role="region"
        aria-label="Difference in YAML"
        // The keyboard must scroll a long difference.
        tabIndex={0}
      >
        {content.diff.map((line, index) => (
          <span key={index} className={LINE[line.mark]}>
            {line.mark === "@" ? `… ${line.text}` : `${line.mark} ${line.text}`}
            {"\n"}
          </span>
        ))}
      </pre>
      <p>The new content names:</p>
      <Names names={content.names} />
    </>
  );
}

/** The content of a decided change. The card loads it when a person opens it. */
export function AutomationDetails(props: Props) {
  const [open, setOpen] = useState(false);
  const content = useContent(props, open);
  return (
    <details
      className="agent-card-details"
      onToggle={(e) => {
        setOpen(e.currentTarget.open);
      }}
    >
      <summary>Show the change</summary>
      <div>
        {open && content.isPending ? <Loading inline /> : null}
        <ErrorMessage error={content.error} />
        {content.data ? <Content content={content.data} /> : null}
      </div>
    </details>
  );
}

export function OpenChange({ agentId, request }: Props) {
  const client = useQueryClient();
  const { writing, digest, action } = request.change;
  const [note, setNote] = useState("");
  const content = useContent({ agentId, request }, true);
  // The operator approves only what the card shows.
  const shown = content.data?.digest === digest ? digest : null;
  const decide = useMutation({
    // The digest to approve, or null to deny.
    mutationFn: (approved: string | null) => {
      const text = note.trim() ? { note: note.trim() } : {};
      return approved
        ? machineChatApi.approveChange(agentId, request.id, {
            ...text,
            digest: approved,
          })
        : machineChatApi.deny(agentId, request.id, text);
    },
    onSettled: async () => {
      await client.invalidateQueries({
        queryKey: machineChatKeys.agent(agentId),
      });
      await client.invalidateQueries({ queryKey: pinKeys.all });
    },
  });
  return (
    <>
      <div className="agent-card-main">
        {content.isPending ? <Loading inline /> : null}
        <ErrorMessage error={content.error} />
        {content.data ? <Content content={content.data} /> : null}
        <p className="agent-card-warning">
          Home Assistant runs an automation with full rights. So it can control
          each entity and call each service, also outside the access of this
          agent. hagent does not check what it does: read it before you approve.
        </p>
        {writing ? (
          <p role="status">
            Home Assistant did not answer the write. hagent looks at the
            automation again in about a minute and records the result.
          </p>
        ) : (
          <input
            type="text"
            aria-label="Note to the agent"
            placeholder="Note to the agent"
            maxLength={2000}
            value={note}
            onChange={(e) => {
              setNote(e.target.value);
            }}
          />
        )}
      </div>
      <ErrorMessage error={decide.error} />
      {writing ? null : (
        <div className="agent-card-actions" role="group" aria-label="Decision">
          <button
            type="button"
            disabled={decide.isPending}
            onClick={() => {
              decide.mutate(null);
            }}
          >
            Deny
          </button>
          <button
            type="button"
            className="agent-card-primary"
            disabled={decide.isPending || shown === null}
            onClick={() => {
              if (shown !== null) decide.mutate(shown);
            }}
          >
            {action === "add" ? "Approve and add" : "Approve and change"}
          </button>
        </div>
      )}
    </>
  );
}
