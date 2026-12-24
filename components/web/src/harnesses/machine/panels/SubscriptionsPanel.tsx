/**
 * The /subscriptions panel (TASK-210.28): one row for each trigger that
 * wakes the agent, with its last wake, the wakes of the last 24 hours and a
 * switch that pauses it. A paused trigger gives no wake and no HA event
 * until the operator turns it on again. The switch is not a definition
 * change: the scheduler holds the state of a trigger. The same is true for the
 * inbox field: it names the inbox that gets the next items (TASK-266.2).
 *
 * Peer messages and webhook ports wake the agent without a trigger
 * (TASK-210.44). They show as status rows with no switch: the peer lists are
 * on /permissions, and the webhook opt-in is on /status. Operator messages
 * and the wakes of the app have no row.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  machineSubscriptionsKey,
  machineSubscriptionsQuery,
  setSubscriptionEnabled,
  setSubscriptionInbox,
  type MachineSubscription,
} from "../../../api/machinePermissions";
import { useId, useState } from "react";
import type { IconName } from "../../../components/ui";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { EmptyState, Icon, Loading } from "../../../components/ui";
import { DENIED_EVENT_TEXT } from "../../../help";
import { denialOf } from "../../../screens/inspect/triggerText";
import { describe, lastLine, peerText, webhookText } from "../subscriptionText";
import type { PanelProps } from "./registry";

export default function SubscriptionsPanel({ agentId }: PanelProps) {
  const found = useQuery(machineSubscriptionsQuery(agentId));
  const client = useQueryClient();
  const turn = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) =>
      setSubscriptionEnabled(agentId, id, enabled),
    onSuccess: async () => {
      await client.invalidateQueries({
        queryKey: machineSubscriptionsKey(agentId),
      });
    },
  });
  if (!found.data)
    return found.error ? <ErrorMessage error={found.error} /> : <Loading />;
  const { items, peers = [], webhooks = [] } = found.data;
  const delivery = found.data.peer_delivery ?? "inbox";
  return (
    <div className="machine-subscriptions">
      <ErrorMessage error={turn.error} />
      {peers.length || webhooks.length ? (
        <h3 className="machine-previous">Triggers</h3>
      ) : null}
      {items.length ? (
        <ul className="machine-subscription-rows" aria-label="Subscriptions">
          {items.map((item) => {
            const busy = turn.isPending && turn.variables.id === item.id;
            const on = busy ? turn.variables.enabled : item.enabled;
            return (
              <SubscriptionRow
                key={item.id}
                agentId={agentId}
                item={item}
                on={on}
                busy={busy}
                onTurn={(enabled) => {
                  turn.mutate({ id: item.id, enabled });
                }}
              />
            );
          })}
        </ul>
      ) : (
        <EmptyState>No trigger wakes this agent.</EmptyState>
      )}
      {peers.length ? (
        <>
          <h3 className="machine-previous">Peer messages</h3>
          <ul className="machine-subscription-rows" aria-label="Peer messages">
            {peers.map((peer) => (
              <SourceRow
                key={peer.agent_id}
                icon="agents"
                {...peerText(peer, delivery)}
              />
            ))}
          </ul>
        </>
      ) : null}
      {webhooks.length ? (
        <>
          <h3 className="machine-previous">Webhooks</h3>
          <ul className="machine-subscription-rows" aria-label="Webhooks">
            {webhooks.map((hook) => (
              <SourceRow key={hook.name} icon="nodes" {...webhookText(hook)} />
            ))}
          </ul>
        </>
      ) : null}
    </div>
  );
}

/** A status row of a wake source with no trigger: no switch. */
function SourceRow({
  icon,
  kind,
  text,
  last,
  ok,
}: {
  icon: IconName;
  kind: string;
  text: string;
  last: string;
  ok: boolean;
}) {
  return (
    <li className={ok ? "machine-subscription" : "machine-subscription is-off"}>
      <span className="machine-subscription-icon" aria-hidden="true">
        <Icon name={icon} size={15} />
      </span>
      <span className="machine-subscription-text">
        <span className="machine-subscription-kind">{nameText(kind, 200)}</span>
        <span className="machine-subscription-what">{nameText(text, 200)}</span>
        <span className="machine-subscription-last">{last}</span>
      </span>
    </li>
  );
}

/** The inbox of a trigger: a text line, and a field after a click. */
function InboxField({
  agentId,
  id,
  inbox,
  label,
}: {
  agentId: string;
  id: string;
  inbox: string;
  label: string;
}) {
  const field = useId();
  const client = useQueryClient();
  const [draft, setDraft] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: (name: string) => setSubscriptionInbox(agentId, id, name),
    onSuccess: async () => {
      await client.invalidateQueries({
        queryKey: machineSubscriptionsKey(agentId),
      });
      setDraft(null);
    },
  });
  // An empty field means the default inbox.
  const name = (draft ?? inbox).trim() || "default";
  if (draft === null)
    return (
      <span className="machine-subscription-inbox">
        Inbox {inbox}
        <button
          type="button"
          className="link"
          aria-label={`Change the inbox of ${label}`}
          onClick={() => {
            setDraft(inbox);
          }}
        >
          Change
        </button>
      </span>
    );
  return (
    <form
      className="machine-subscription-inbox"
      onSubmit={(e) => {
        e.preventDefault();
        if (name !== inbox && !save.isPending) save.mutate(name);
      }}
    >
      <label htmlFor={field}>Inbox</label>
      <input
        id={field}
        type="text"
        aria-label={`Inbox of ${label}`}
        autoCapitalize="none"
        autoComplete="off"
        spellCheck={false}
        maxLength={64}
        disabled={save.isPending}
        autoFocus
        value={draft}
        onChange={(e) => {
          setDraft(e.target.value);
        }}
      />
      <button type="submit" disabled={save.isPending || name === inbox}>
        Save
      </button>
      <button
        type="button"
        disabled={save.isPending}
        onClick={() => {
          save.reset();
          setDraft(null);
        }}
      >
        Cancel
      </button>
      <ErrorMessage error={save.error} />
    </form>
  );
}

function SubscriptionRow({
  agentId,
  item,
  on,
  busy,
  onTurn,
}: {
  agentId: string;
  item: MachineSubscription;
  on: boolean;
  busy: boolean;
  onTurn: (enabled: boolean) => void;
}) {
  const { kind, text } = describe(item);
  const note = item.trigger.note ?? item.trigger.instructions;
  // Why the agent got no wake (TASK-233). A paused trigger gets no event.
  const denial = on && item.last_event ? denialOf(item.last_event) : null;
  return (
    <li
      className={on ? "machine-subscription" : "machine-subscription is-off"}
      aria-busy={busy}
    >
      <span className="machine-subscription-icon" aria-hidden="true">
        <Icon
          name={item.trigger.type === "time" ? "clock" : "bolt"}
          size={15}
        />
      </span>
      <div className="machine-subscription-text">
        <span className="machine-subscription-kind">{kind}</span>
        <span className="machine-subscription-what">{nameText(text, 200)}</span>
        {note ? (
          <span className="machine-subscription-note">
            {nameText(note, 200)}
          </span>
        ) : null}
        <span className="machine-subscription-last">{lastLine(item, on)}</span>
        {item.inbox === undefined ? null : (
          <InboxField
            agentId={agentId}
            id={item.id}
            inbox={item.inbox}
            label={`${kind}: ${text}`}
          />
        )}
        {denial ? (
          <span className="machine-subscription-denied">
            <span>{nameText(denial.what, 300)}</span>
            {denial.reason === null ? null : (
              <span>
                {nameText(DENIED_EVENT_TEXT.reason(denial.reason), 300)}
              </span>
            )}
            <span className="machine-subscription-next">{denial.next}</span>
          </span>
        ) : null}
      </div>
      <label className="switch">
        <input
          type="checkbox"
          role="switch"
          aria-label={`${kind}: ${text}`}
          checked={on}
          disabled={busy}
          onChange={() => {
            onTurn(!on);
          }}
        />
      </label>
    </li>
  );
}
