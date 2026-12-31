/** The image that an agent started from (TASK-264.2). It never changes. */
import { queryOptions } from "@tanstack/react-query";
import { machineNewApi, machineNewKeys } from "../../api/machineNew";

export const imageQuery = (agentId: string) =>
  queryOptions({
    queryKey: machineNewKeys.image(agentId),
    queryFn: () => machineNewApi.image(agentId),
    staleTime: Infinity,
    retry: false,
  });
