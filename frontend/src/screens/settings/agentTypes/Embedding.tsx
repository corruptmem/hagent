import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../../../api/client";
import {
  keys,
  knowledgeSettingsQuery,
  knowledgeStatusQuery,
} from "../../../api/queries";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { DefaultsProvider, FormSection } from "../../../components/defaults";
import { Field } from "../../../components/fields";
import { fieldProps, helpId } from "../../../components/helpProps";
import { HelpText } from "../../../components/helpText";
import { NOTES, SETTINGS_SECTIONS as SECTION } from "../../../help";
import {
  DECISION_PROVIDERS,
  type EmbeddingModel,
  type Provider,
} from "../../../api/types";
import { PROVIDER_NAMES, formatSetting, text } from "../model";

export function Embedding() {
  const client = useQueryClient();
  const current = useQuery(knowledgeSettingsQuery());
  const status = useQuery(knowledgeStatusQuery());
  if (current.error) return <ErrorMessage error={current.error} />;
  if (!current.data) return null;
  return (
    <EmbeddingForm
      key={JSON.stringify(current.data.embedding)}
      current={current.data.embedding}
      status={status.data}
      onSaved={async () => {
        await client.invalidateQueries({ queryKey: keys.knowledge });
      }}
    />
  );
}

function EmbeddingForm({
  current,
  status,
  onSaved,
}: {
  current: EmbeddingModel | null;
  status: { search_mode: string; pending_embeddings: number } | undefined;
  onSaved: () => Promise<void>;
}) {
  const [provider, setProvider] = useState<Provider>(
    current?.provider ?? "openai",
  );
  const [model, setModel] = useState(current?.model ?? "");
  const [dimensions, setDimensions] = useState(
    current?.dimensions ? String(current.dimensions) : "",
  );
  const draft: EmbeddingModel | null = model.trim()
    ? {
        provider,
        model: model.trim(),
        ...(dimensions ? { dimensions: Number(dimensions) } : {}),
      }
    : null;
  const changed =
    draft !== null &&
    (draft.provider !== current?.provider ||
      draft.model !== current.model ||
      (draft.dimensions ?? null) !== (current.dimensions ?? null));
  const save = useMutation({
    mutationFn: (value: EmbeddingModel | null) => api.setEmbedding(value),
    onSuccess: onSaved,
  });

  return (
    <DefaultsProvider
      source={{
        values: { embedding: current },
        defaults: { embedding: null },
        apply: async () => {
          await save.mutateAsync(null);
        },
        format: formatSetting,
        note: NOTES.embeddingReset,
        busy: save.isPending,
      }}
    >
      <FormSection
        legend={SECTION.embedding.title}
        help={SECTION.embedding.intro}
        paths={["embedding"]}
      >
        <Field path="embedding" {...fieldProps(text("embedding"))}>
          <p data-path="embedding">
            Current:{" "}
            {current ? (
              <code>
                {current.provider} · {current.model}
                {current.dimensions
                  ? ` · ${current.dimensions} dimensions`
                  : ""}
              </code>
            ) : (
              <span className="muted">none (keyword search only)</span>
            )}
            {status ? (
              <span className="muted">
                {" "}
                · search: {status.search_mode} · {status.pending_embeddings}{" "}
                texts wait for a vector
              </span>
            ) : null}
          </p>
        </Field>
        <div className="row">
          <div className="field">
            <label htmlFor="embedding-provider">
              {text("embedding.provider").label}
            </label>
            <select
              id="embedding-provider"
              aria-describedby={`${helpId("embedding.provider")} ${helpId("embedding")}`}
              value={provider}
              onChange={(e) => {
                setProvider(e.target.value as Provider);
              }}
            >
              {DECISION_PROVIDERS.map((p) => (
                <option key={p} value={p}>
                  {PROVIDER_NAMES[p]}
                </option>
              ))}
            </select>
            <HelpText
              path="embedding.provider"
              text={text("embedding.provider")}
            />
          </div>
          <div className="field">
            <label htmlFor="embedding-model">
              {text("embedding.model").label}
            </label>
            <input
              id="embedding-model"
              aria-describedby={`${helpId("embedding.model")} ${helpId("embedding")}`}
              placeholder="text-embedding-3-small"
              value={model}
              onChange={(e) => {
                setModel(e.target.value);
              }}
            />
            <HelpText path="embedding.model" text={text("embedding.model")} />
          </div>
          <div className="field">
            <label htmlFor="embedding-dimensions">
              {text("embedding.dimensions").label}
            </label>
            <input
              id="embedding-dimensions"
              aria-describedby={`${helpId("embedding.dimensions")} ${helpId("embedding")}`}
              type="number"
              min={1}
              placeholder="Model default"
              value={dimensions}
              onChange={(e) => {
                setDimensions(e.target.value);
              }}
            />
            <HelpText
              path="embedding.dimensions"
              text={text("embedding.dimensions")}
            />
          </div>
        </div>
        {changed ? (
          <div className="warning-box" role="note">
            <p>{NOTES.embeddingSends(PROVIDER_NAMES[provider])}</p>
            <p>{NOTES.embeddingReindex}</p>
          </div>
        ) : null}
        <ErrorMessage error={save.error} />
        <button
          type="button"
          className="primary"
          disabled={!changed || save.isPending}
          aria-busy={save.isPending}
          onClick={() => {
            save.mutate(draft);
          }}
        >
          Save and re-index
        </button>{" "}
        {current ? (
          <button
            type="button"
            onClick={() => {
              save.mutate(null);
            }}
          >
            Turn off vector search
          </button>
        ) : null}
      </FormSection>
    </DefaultsProvider>
  );
}
