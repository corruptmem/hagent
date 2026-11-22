import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { agentsQuery } from "../api/queries";
import { ADMIN } from "../help";
import { aboutValue, findAdmin, type About } from "./about";

/**
 * "Ask the admin agent": a link that opens a new chat with the admin agent,
 * with the item as the start of the message. It shows nothing when there
 * is no live admin agent, or when the item is the admin agent itself.
 */
export function AskAdmin({ about }: { about: About }) {
  const agents = useQuery(agentsQuery());
  const admin = findAdmin(agents.data);
  if (!admin) return null;
  if (about.kind === "agent" && about.agentId === admin.id) return null;
  return (
    <Link
      to="/agents/$agentId/chat"
      params={{ agentId: admin.id }}
      search={{ about: aboutValue(about) }}
      className="button"
      title={ADMIN.askTitle}
    >
      {ADMIN.ask}
    </Link>
  );
}
