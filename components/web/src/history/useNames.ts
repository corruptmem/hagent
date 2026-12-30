/** The names of the agents and of the HA targets that a definition holds by
 * ID (TASK-293.6). Without the data, the ID shows. */
import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { haCatalogQuery } from "../api/machinePermissions";
import { agentsQuery } from "../api/queries";
import { nameText } from "../components/plainText";
import type { Names } from "./definitionChanges";

export function useNames(): Names {
  const agents = useQuery(agentsQuery()).data;
  const catalog = useQuery(haCatalogQuery()).data;
  return useMemo(
    () => ({
      agent: (id) => nameText(agents?.find((a) => a.id === id)?.name ?? id),
      target: (kind, id) =>
        nameText(catalog?.[kind].find((t) => t.id === id)?.name ?? id),
    }),
    [agents, catalog],
  );
}
