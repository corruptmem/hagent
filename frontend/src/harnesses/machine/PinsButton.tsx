/**
 * The pins button of the top bar (TASK-210.22): the number of open pins,
 * red when one is critical. It opens the pins panel. With no open pin it is
 * not there.
 */
import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { agentPinsQuery } from "../../api/pins";
import { Icon } from "../../components/ui";

export default function PinsButton({ agentId }: { agentId: string }) {
  const { data } = useQuery(agentPinsQuery(agentId));
  const pins = (data?.pins ?? []).filter((p) => p.open);
  if (pins.length === 0) return null;
  const critical = pins.some((p) => p.critical);
  const label = pins.length === 1 ? "1 pin" : `${String(pins.length)} pins`;
  return (
    <Link
      to="/agents/$agentId/chat"
      params={{ agentId }}
      search={{ view: "pins" }}
      className={critical ? "pins-button critical" : "pins-button"}
      aria-label={`${label}${critical ? ", critical" : ""}: open the pins`}
    >
      <Icon name="pin" size={14} />
      <span aria-hidden="true">
        {pins.length}
        <span className="pins-word">
          {pins.length === 1 ? " pin" : " pins"}
        </span>
      </span>
    </Link>
  );
}
