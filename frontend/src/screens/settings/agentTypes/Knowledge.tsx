import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { api } from "../../../api/client";
import {
  keys,
  knowledgeSettingsQuery,
  knowledgeStatusQuery,
} from "../../../api/queries";
import {
  DECISION_PROVIDERS,
  type EmbeddingModel,
  type KnowledgeStatus,
  type Provider,
  type ScopedSettings,
} from "../../../api/types";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { Toggletip } from "../../../components/Explain";
import { helpContent, helpId } from "../../../components/helpProps";
import { Dialog, Loading } from "../../../components/ui";
import { NOTES, SETTINGS_SECTIONS as SECTION } from "../../../help";
import { PROVIDER_NAMES, text } from "../model";
import { SettingCard } from "../parts";

/** The knowledge page: the state of the search and the embedding model.
 * The waiting texts are those of the agent type. The app has one embedding
 * model, so a change applies to each agent type. */
export function KnowledgePage({ data }: { data: ScopedSettings }) {
  const current = useQuery(knowledgeSettingsQuery());
  const status = useQuery(knowledgeStatusQuery(data.scope.scope));
  if (current.error) return <ErrorMessage error={current.error} />;
  if (!current.data) return <Loading />;
  return (
    <EmbeddingCard
      key={JSON.stringify(current.data.embedding)}
      current={current.data.embedding}
      status={status.data}
      statusError={status.error}
    />
  );
}

function StatusTiles({
  status,
  current,
}: {
  status: KnowledgeStatus | undefined;
  current: EmbeddingModel | null;
}) {
  const tiles: [string, string][] = [
    [
      status
        ? status.search_mode === "hybrid"
          ? "Keyword and vector"
          : "Keyword only"
        : "…",
      "Search mode",
    ],
    [current?.model ?? "None", "Embedding model in use"],
    [
      status ? status.pending_embeddings.toLocaleString() : "…",
      "Texts waiting for a vector",
    ],
  ];
  return (
    <div className="stat-tiles-field">
      <dl className="stat-tiles" aria-label="Search status">
        {tiles.map(([value, name]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {/* With a model, keyword search only is a fault. */}
      {current &&
      status?.search_mode === "keyword" &&
      status.fallback_reason ? (
        <p className="health-line error" role="status">
          {status.fallback_reason}
        </p>
      ) : null}
    </div>
  );
}

function EmbeddingCard({
  current,
  status,
  statusError,
}: {
  current: EmbeddingModel | null;
  status: KnowledgeStatus | undefined;
  statusError: Error | null;
}) {
  const client = useQueryClient();
  const [provider, setProvider] = useState<Provider>(
    current?.provider ?? "openai",
  );
  const [model, setModel] = useState(current?.model ?? "");
  const [dimensions, setDimensions] = useState(
    current?.dimensions ? String(current.dimensions) : "",
  );
  const [turnOff, setTurnOff] = useState(false);
  const length = dimensions.trim();
  const badLength = length !== "" && !/^0*[1-9]\d*$/.test(length);
  const draft: EmbeddingModel | null = model.trim()
    ? {
        provider,
        model: model.trim(),
        ...(length && !badLength ? { dimensions: Number(length) } : {}),
      }
    : null;
  const changed =
    draft !== null &&
    (draft.provider !== current?.provider ||
      draft.model !== current.model ||
      (draft.dimensions ?? null) !== (current.dimensions ?? null));
  const save = useMutation({
    mutationFn: (value: EmbeddingModel | null) => api.setEmbedding(value),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: keys.knowledge });
    },
  });
  return (
    <SettingCard
      title={SECTION.embedding.title}
      help={SECTION.embedding.intro}
      save={{
        label: "Save and re-index",
        dirty: changed,
        blocked: badLength ? NOTES.dimensionsInvalid : undefined,
        busy: save.isPending,
        error: save.error,
        onSave: () => {
          save.mutate(draft);
        },
        extra: current ? (
          <button
            type="button"
            disabled={save.isPending}
            onClick={() => {
              setTurnOff(true);
            }}
          >
            Turn off vector search
          </button>
        ) : null,
      }}
    >
      <ErrorMessage error={statusError} />
      <StatusTiles status={status} current={current} />
      <EmbeddingField path="embedding.provider">
        <select
          id="embedding.provider"
          aria-describedby={helpId("embedding.provider")}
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
      </EmbeddingField>
      <EmbeddingField path="embedding.model">
        <input
          id="embedding.model"
          aria-describedby={helpId("embedding.model")}
          placeholder="text-embedding-3-small"
          value={model}
          onChange={(e) => {
            setModel(e.target.value);
          }}
        />
      </EmbeddingField>
      <EmbeddingField path="embedding.dimensions">
        <input
          id="embedding.dimensions"
          aria-describedby={helpId("embedding.dimensions")}
          // A number input gives an empty text for "12e", and an empty text
          // means the model default. A text input keeps what was typed.
          type="text"
          inputMode="numeric"
          autoComplete="off"
          aria-invalid={badLength}
          placeholder="Model default"
          value={dimensions}
          onChange={(e) => {
            setDimensions(e.target.value);
          }}
        />
      </EmbeddingField>
      {changed ? (
        <div className="warning-box" role="note">
          <p>{NOTES.embeddingSends(PROVIDER_NAMES[provider])}</p>
          <p>{NOTES.embeddingReindex}</p>
        </div>
      ) : null}
      {turnOff ? (
        <Dialog
          label="Turn off vector search"
          onClose={() => {
            setTurnOff(false);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setTurnOff(false);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className="primary"
                onClick={() => {
                  setTurnOff(false);
                  save.mutate(null);
                }}
              >
                Turn off
              </button>
            </>
          }
        >
          <p>{NOTES.embeddingReset}</p>
        </Dialog>
      ) : null}
    </SettingCard>
  );
}

function EmbeddingField({
  path,
  children,
}: {
  path: string;
  children: ReactNode;
}) {
  const entry = text(path);
  return (
    <div className="field setting-field">
      <div className="field-label">
        <label htmlFor={path}>{entry.label}</label>
        <Toggletip name={entry.label}>{helpContent(entry)}</Toggletip>
      </div>
      <div className="setting-control">{children}</div>
      <span className="visually-hidden" id={helpId(path)}>
        {helpContent(entry)}
      </span>
    </div>
  );
}
