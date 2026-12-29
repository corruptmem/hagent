import type { TriggerEvent } from "../../api/types";
import { visible } from "../../components/plainText";
import { DENIED_EVENT_TEXT as TEXT } from "../../help";

/** The start of the detail of an event type that HA refused. */
const HA_REFUSED = "ha_refused:";

/** Why the app did not deliver an event, and what the operator can do. */
export interface Denial {
  what: string;
  reason: string | null;
  next: string;
}

/**
 * The denial of an event, or null when the event has another outcome. The
 * reason is text of HA, and an agent writes the names: both can hold hidden
 * characters.
 */
export function denialOf(event: TriggerEvent): Denial | null {
  if (event.outcome !== "denied") return null;
  const detail = event.detail ?? "";
  if (detail.startsWith(HA_REFUSED)) {
    const reason = visible(detail.slice(HA_REFUSED.length).trim());
    return {
      what: TEXT.refused(visible(event.event_type)),
      reason: reason || null,
      next: TEXT.refusedNext,
    };
  }
  const name = visible(event.entity_id ?? event.event_type);
  if (detail === "registry_unavailable")
    return {
      what: TEXT.noRegistry(name),
      reason: null,
      next: TEXT.noRegistryNext,
    };
  if (detail === "registry_changing")
    return {
      what: TEXT.noRegistry(name),
      reason: null,
      next: TEXT.registryChangingNext,
    };
  return {
    what: TEXT.scope(name),
    reason: (TEXT.codes[detail] ?? visible(detail)) || null,
    next: TEXT.scopeNext,
  };
}
