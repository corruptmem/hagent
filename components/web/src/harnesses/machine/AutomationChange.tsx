/**
 * The new or changed automation of a request (TASK-290, design-machine section
 * 5.17). The operator sees the difference in YAML and what the new content
 * names, then approves or denies it.
 *
 * HA runs an automation with full rights, so the scope of the agent is no limit
 * for the content. The card says so and does not claim a check. An approval
 * names the digest of the content that the card shows. The app writes this
 * content, or nothing.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  machineChatApi,
  machineChatKeys,
  type AutomationChangeRequest,
  type AutomationContent,
  type ChangeRequest,
} from "../../api/machineChat";
import { pinKeys } from "../../api/pins";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Loading } from "../../components/ui";
import { SettledButton } from "./SettledButton";
import { useKept } from "./kept";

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
        <li>
          Blueprint: {names.blueprint}. The lists show what it named when the
          agent sent the change. A later change of the blueprint also changes
          this automation.
        </li>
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
  const [open, setOpen] = useKept(`${props.request.id}:open`, false);
  const content = useContent(props, open);
  return (
    <details
      className="agent-card-details"
      open={open}
      onToggle={(e) => {
        setOpen(e.currentTarget.open);
      }}
    >
      <summary>Show the change</summary>
      <div>
        {open && content.isPending ? <Loading inline /> : null}
        <ErrorMessage error={content.error} />
        {content.data ? <Content content={content.data} /> : null}
        <p>
          Undo stops when the automation has another content now. An edit in
          Home Assistant at the same moment as the undo can be lost.
        </p>
      </div>
    </details>
  );
}

/** The automation of the change: its name and its entity. */
export function AutomationName({
  request,
}: {
  request: AutomationChangeRequest;
}) {
  const { action, automation_id: id, name, target } = request.change;
  // The entity of a new automation can come after the card.
  const entity = request.change.entity_id ?? target;
  const label = name && entity ? `${name} (${entity})` : name || entity;
  // An undo, or the approval of an edit, goes to an automation of now.
  const needed =
    request.state === "approved" ||
    (request.state === "open" && action === "edit");
  return (
    <>
      <p>Automation: {label ?? "no name"}</p>
      {entity && target && target !== entity ? (
        <p>In Home Assistant, it is now {target}.</p>
      ) : null}
      {needed && !target ? (
        <p>
          It has no entity in Home Assistant now. Its ID in the configuration is{" "}
          {id}.
        </p>
      ) : null}
    </>
  );
}

/** The app does not know if HA did the write or the undo. */
export function Waiting({
  agentId,
  request,
}: {
  agentId: string;
  request: ChangeRequest;
}) {
  const files = request.kind === "file_change";
  const what = files ? "files" : "automation";
  const client = useQueryClient();
  const release = useMutation({
    mutationFn: () =>
      machineChatApi.release(
        agentId,
        request.id,
        request.change.operation ?? "",
      ),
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
        <p role="status">
          hagent waits for the answer of Home Assistant about{" "}
          {request.change.undoing ? "the undo" : "the change"}. It asks for the
          result again and again, and records it when it sees it. Until then, it
          starts no other change of{" "}
          {files ? "the config files" : "this automation"}.
        </p>
        <p>
          If no answer comes, look at the {what} in Home Assistant. Then end the
          wait. Home Assistant can still make the change later.
        </p>
      </div>
      <ErrorMessage error={release.error} />
      <div className="agent-card-actions" role="group" aria-label="Wait">
        <button
          type="button"
          disabled={release.isPending}
          onClick={() => {
            release.mutate();
          }}
        >
          End the wait
        </button>
      </div>
    </>
  );
}

export function OpenChange({ agentId, request }: Props) {
  const client = useQueryClient();
  const { writing, digest, action, right_off: rightOff } = request.change;
  const [note, setNote] = useKept(`${request.id}:change-note`, "");
  const content = useContent({ agentId, request }, true);
  // The operator approves only what the card shows.
  const seen = content.data?.diff.some((d) => d.mark === "+" || d.mark === "-");
  const shown = seen && content.data?.digest === digest ? digest : null;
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
        {rightOff && !writing ? (
          <p>
            The agent has no right to propose this any more. Your approval still
            works.
          </p>
        ) : null}
        {writing ? null : (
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
      {writing ? (
        <Waiting agentId={agentId} request={request} />
      ) : (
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
          <SettledButton
            className="agent-card-primary"
            disabled={decide.isPending || shown === null}
            onPress={() => {
              if (shown !== null) decide.mutate(shown);
            }}
          >
            {action === "add" ? "Approve and add" : "Approve and change"}
          </SettledButton>
        </div>
      )}
    </>
  );
}
