import { useMutation, useQueryClient } from "@tanstack/react-query";
import { createContext, useContext } from "react";
import { api } from "../../api/client";
import { integrationKey } from "../../api/integration";
import { keys } from "../../api/queries";
import { budgetsKey } from "../../api/usage";
import type {
  ScopedSettings,
  SettingValues,
  SettingsResponse,
} from "../../api/types";
import { scopedChanges, scopeView } from "./scopes";

/** The view of the open page, for `usePatch`. */
export const ViewContext = createContext<ScopedSettings | null>(null);

/** Put a saved settings response in the query cache. Fetch the budgets
 * again: they hold the credit line, and its "low" state follows the
 * threshold and the OpenRouter key. Fetch the state of the integration again:
 * it says which report times the agents get. */
export async function settingsSaved(
  client: ReturnType<typeof useQueryClient>,
  result: SettingsResponse,
) {
  client.setQueryData(keys.settings, result);
  await Promise.all([
    client.invalidateQueries({ queryKey: budgetsKey }),
    client.invalidateQueries({ queryKey: integrationKey }),
  ]);
}

/** The changes of a save, or a function that makes them from the newest
 * stored values. */
export type Changes =
  Partial<SettingValues> | ((stored: SettingValues) => Partial<SettingValues>);

/**
 * Save a settings change of the open page and put the response in the
 * query cache. A name that the scope does not hold is left out. The saves
 * run one after the other, so a field that is a part of one setting (an
 * object) always starts from the stored value of the other parts.
 */
export function usePatch() {
  const client = useQueryClient();
  const view = useContext(ViewContext);
  return useMutation({
    scope: { id: "settings" },
    mutationFn: (changes: Changes) => {
      if (!view) throw new Error("no settings page");
      const newest = client.getQueryData<SettingsResponse>(keys.settings);
      const stored = newest ? scopeView(newest, view.scope) : view;
      return api.patchSettings(
        scopedChanges(
          view,
          typeof changes === "function" ? changes(stored.settings) : changes,
        ),
      );
    },
    onSuccess: async (data) => {
      await settingsSaved(client, data);
    },
  });
}
