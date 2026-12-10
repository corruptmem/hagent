import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../../api/client";
import { keys, knowledgeSettingsQuery } from "../../api/queries";
import { ErrorMessage } from "../../components/ErrorMessage";
import { ChangeList } from "../../components/defaults";
import { formatValue } from "../../components/defaultsContext";
import { Dialog, Loading } from "../../components/ui";
import { PROVIDERS, type SettingsResponse } from "../../api/types";
import { PROVIDER_NAMES, formatSetting } from "./model";
import { settingsSaved } from "./usePatch";
import { baseName } from "./scopes";

/**
 * "Reset all settings". The API keys stay unless the person selects the
 * key option. The embedding model has its own option, because a change of
 * it changes the search of all agents.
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
  const [embeddingOff, setEmbeddingOff] = useState(false);
  const embedding = useQuery(knowledgeSettingsQuery());
  const preview = useQuery({
    queryKey: ["settings-reset-preview", apiKeys],
    queryFn: () => api.previewSettingsReset({ api_keys: apiKeys }),
    staleTime: 0,
  });
  const storedKeys = PROVIDERS.filter(
    (p) => data.keys[p].source === "settings",
  );
  const hasEmbedding = Boolean(embedding.data?.embedding);
  const reset = useMutation({
    mutationFn: async () => {
      const result = await api.resetSettings({ api_keys: apiKeys });
      if (embeddingOff && hasEmbedding) await api.setEmbedding(null);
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
    !(embeddingOff && hasEmbedding);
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
      {hasEmbedding ? (
        <label className="checkbox">
          <input
            type="checkbox"
            checked={embeddingOff}
            onChange={(e) => {
              setEmbeddingOff(e.target.checked);
            }}
          />
          Also turn off the embedding model (search then uses keywords only)
        </label>
      ) : null}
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
      {embeddingOff && hasEmbedding ? (
        <p role="note">
          The embedding model is turned off. To turn it on again, choose the
          model again.
        </p>
      ) : null}
    </Dialog>
  );
}
