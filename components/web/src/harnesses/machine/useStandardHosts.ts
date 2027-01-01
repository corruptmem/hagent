/**
 * The standard list of developer hosts (TASK-321). It is a setting. The definition
 * of an agent has only a switch for it.
 */
import { useQuery } from "@tanstack/react-query";
import { settingsQuery } from "../../api/queries";

const NAME = "machine.egress_standard_hosts";

/** The hosts of the list, or undefined while the app did not give them. */
export function useStandardHosts(): {
  hosts: string[] | undefined;
  error: unknown;
} {
  const { data, error } = useQuery(settingsQuery());
  const found = data && (data.settings[NAME] ?? data.defaults[NAME] ?? []);
  return { hosts: found as string[] | undefined, error };
}
