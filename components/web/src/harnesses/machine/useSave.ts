/** One change of the definition at a time, for the rows of a panel. */
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { keys } from "../../api/queries";
import type { AgentDefinition } from "../../api/types";
import { changeDefinition } from "./changeDefinition";

export type Change = (definition: AgentDefinition) => AgentDefinition;

/** One save at a time. `busy` names the row whose save runs. */
export function useSave(agentId: string) {
  const client = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const save = async (key: string, change: Change): Promise<boolean> => {
    if (busy !== null) return false;
    setBusy(key);
    setError(null);
    try {
      await changeDefinition(client, agentId, change);
      await client.invalidateQueries({ queryKey: keys.agents });
      return true;
    } catch (err) {
      setError(err);
      return false;
    } finally {
      setBusy(null);
    }
  };
  return { busy, error, save };
}

export type Saving = ReturnType<typeof useSave>;
