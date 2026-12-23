import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { openPinsQuery } from "../api/pins";
import { ErrorMessage } from "../components/ErrorMessage";
import { Icon, StatusChip } from "../components/ui";
import { PIN_TEXT } from "../help";
import { ago, when } from "./inspect/format";

/**
 * The open pins of all agents on the home screen (TASK-158): the chat
 * messages that wait for a response of the operator. Each row opens the
 * chat of its agent. With no open pin the list shows nothing.
 */
export function PinnedList() {
  const pins = useQuery(openPinsQuery());
  if (pins.error) return <ErrorMessage error={pins.error} />;
  const items = pins.data?.pins ?? [];
  if (items.length === 0) return null;
  return (
    <section className="pinned-list" aria-label={PIN_TEXT.bar}>
      <h2>
        {PIN_TEXT.list} <StatusChip tone="warning">{items.length}</StatusChip>
      </h2>
      <ul>
        {items.map((pin) => (
          <li key={pin.id}>
            <Icon name="pin" size={14} />
            <Link
              to="/agents/$agentId/chat"
              params={{ agentId: pin.agent_id }}
              search={{}}
            >
              <strong>{pin.agent_name ?? pin.agent_id}</strong>: {pin.title}
            </Link>
            <span className="muted" title={when(pin.pinned_at)}>
              {ago(pin.pinned_at)}
            </span>
            {pin.reply_count > 0 ? (
              <span className="muted">
                {pin.reply_count === 1
                  ? "1 reply"
                  : `${String(pin.reply_count)} replies`}
              </span>
            ) : null}
          </li>
        ))}
      </ul>
    </section>
  );
}
