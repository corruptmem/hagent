import {
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../../api/client";
import { keys, knowledgeSettingsQuery } from "../../api/queries";
import { ErrorMessage } from "../../components/ErrorMessage";
import { ChangeList } from "../../components/defaults";
import { formatValue } from "../../components/defaultsContext";
import { Dialog, Loading } from "../../components/ui";
import { useStoreHarnesses } from "../../harnesses/descriptors";
import { PROVIDERS, type SettingsResponse } from "../../api/types";
import { PROVIDER_NAMES, formatSetting } from "./model";
import { settingsSaved } from "./usePatch";
import { baseName } from "./scopes";

/**
 * "Reset all settings". The API keys stay unless the person selects the
 * key option. The embedding model of each agent type has its own option,
 * because it is not a setting of `api/settings`.
 */
export function ResetAllDialog({
  data,
  onClose,
}: {
  data: SettingsResponse;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const [apiKeys, setApiKeys] = useState(false);
  const harnesses = useStoreHarnesses();
  const models = useQueries({
    queries: harnesses.map((h) => knowledgeSettingsQuery(h.kind)),
  });
  // The agent types with an embedding model, and those to turn off.
  const embedding = harnesses.filter((_, i) => models[i]?.data?.embedding);
  const [chosen, setChosen] = useState<readonly string[]>([]);
  const off = embedding.filter((h) => chosen.includes(h.kind));
  const preview = useQuery({
    queryKey: ["settings-reset-preview", apiKeys],
    queryFn: () => api.previewSettingsReset({ api_keys: apiKeys }),
    staleTime: 0,
  });
  const storedKeys = PROVIDERS.filter(
    (p) => data.keys[p].source === "settings",
  );
  const reset = useMutation({
    mutationFn: async () => {
      const result = await api.resetSettings({ api_keys: apiKeys });
      for (const h of off) await api.setEmbedding(h.kind, null);
      return result;
    },
    onSuccess: async (result) => {
      await settingsSaved(client, result);
      await client.invalidateQueries({ queryKey: keys.knowledge });
      onClose();
    },
  });
  const changes = (preview.data?.changes ?? []).map((c) => ({
    path: c.name,
    old: c.old,
    new: c.default,
  }));
  const deletedKeys = preview.data?.api_keys ?? [];
  const nothing =
    preview.data !== undefined &&
    changes.length === 0 &&
    deletedKeys.length === 0 &&
    off.length === 0;
  return (
    <Dialog
      label="Reset all settings"
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="primary"
            disabled={!preview.data || nothing || reset.isPending}
            aria-busy={reset.isPending}
            onClick={() => {
              reset.mutate();
            }}
          >
            Reset all
          </button>
        </>
      }
    >
      <p>
        Every setting returns to its default. The API keys stay unless you
        select the option below.
      </p>
      {storedKeys.length > 0 ? (
        <label className="checkbox">
          <input
            type="checkbox"
            checked={apiKeys}
            onChange={(e) => {
              setApiKeys(e.target.checked);
            }}
          />
          Also delete the API keys set here
        </label>
      ) : null}
      {embedding.map((h) => (
        <label className="checkbox" key={h.kind}>
          <input
            type="checkbox"
            checked={chosen.includes(h.kind)}
            onChange={(e) => {
              setChosen(
                e.target.checked
                  ? [...chosen, h.kind]
                  : chosen.filter((k) => k !== h.kind),
              );
            }}
          />
          Also turn off the vector search of {h.title} agents
        </label>
      ))}
      <ErrorMessage error={preview.error ?? reset.error} />
      {preview.isPending ? (
        <Loading />
      ) : (
        <ChangeList
          changes={changes}
          show={(path, value) =>
            formatSetting(baseName(path), value) ?? formatValue(value)
          }
        />
      )}
      {deletedKeys.length > 0 ? (
        <p role="note">
          These API keys are deleted:{" "}
          {deletedKeys.map((p) => PROVIDER_NAMES[p]).join(", ")}.
        </p>
      ) : null}
    </Dialog>
  );
}
