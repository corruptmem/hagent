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
  type ConfirmedEstimate,
  type EmbeddingModel,
  type KnowledgeStatus,
  type Provider,
  type ScopedSettings,
} from "../../../api/types";
import {
  AgentsWithoutBudget,
  EstimateDialog,
} from "../../../components/EmbeddingEstimate";
import { confirmedOf, estimateOf } from "../../../components/estimate";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { Toggletip } from "../../../components/Explain";
import { helpContent, helpId } from "../../../components/helpProps";
import { Dialog, Loading } from "../../../components/ui";
import { NOTES, SETTINGS_SECTIONS as SECTION } from "../../../help";
import { PROVIDER_NAMES, text } from "../model";
import { SettingCard } from "../parts";

/** The knowledge page of an agent type: the state of its search and its
 * embedding model (TASK-231.6). */
export function KnowledgePage({ data }: { data: ScopedSettings }) {
  const kind = data.scope.scope;
  const current = useQuery(knowledgeSettingsQuery(kind));
  const status = useQuery(knowledgeStatusQuery(kind));
  if (current.error) return <ErrorMessage error={current.error} />;
  if (!current.data) return <Loading />;
  return (
    <EmbeddingCard
      key={`${kind} ${JSON.stringify(current.data.embedding)}`}
      kind={kind}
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
  // After a change, the search uses the old model until each text has a
  // vector of the new one.
  const inUse = status ? status.search_embedding : current;
  const changing =
    current !== null && inUse !== null && !sameModel(inUse, current);
  const tiles: [string, string][] = [
    [
      status
        ? status.search_mode === "hybrid"
          ? "Keyword and vector"
          : "Keyword only"
        : "…",
      "Search mode",
    ],
    [inUse?.model ?? "None", "Embedding model in use"],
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
      {changing ? (
        <p className="health-line" role="status">
          The search changes to {current.model} when each text has a vector.
        </p>
      ) : null}
      <AgentsWithoutBudget agents={status?.budget_skipped_texts ?? []} />
      {/* With a model, keyword search only is a fault. */}
      {current &&
      status?.search_mode === "keyword" &&
      status.fallback_reason ? (
        <p className="health-line error" role="status">
          {status.fallback_reason}
        </p>
      ) : current && status?.last_error ? (
        <p className="health-line error" role="status">
          New vectors fail: {status.last_error}
        </p>
      ) : null}
    </div>
  );
}

function sameModel(a: EmbeddingModel, b: EmbeddingModel): boolean {
  return (
    a.provider === b.provider &&
    a.model === b.model &&
    (a.dimensions ?? null) === (b.dimensions ?? null)
  );
}

function EmbeddingCard({
  kind,
  current,
  status,
  statusError,
}: {
  kind: string;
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
    draft !== null && (current === null || !sameModel(draft, current));
  const save = useMutation({
    mutationFn: ({
      value,
      confirmed,
    }: {
      value: EmbeddingModel | null;
      confirmed: ConfirmedEstimate | null;
    }) => api.setEmbedding(kind, value, confirmed),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: keys.knowledge });
    },
  });
  const estimate = estimateOf(save.error);
  return (
    <SettingCard
      title={SECTION.embedding.title}
      help={SECTION.embedding.intro}
      save={{
        dirty: changed,
        blocked: badLength ? NOTES.dimensionsInvalid : undefined,
        busy: save.isPending,
        error: estimate ? null : save.error,
        onSave: () => {
          save.mutate({ value: draft, confirmed: null });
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
        </div>
      ) : null}
      {estimate ? (
        <EstimateDialog
          estimate={estimate}
          confirmed={save.variables?.confirmed ?? null}
          onClose={() => {
            save.reset();
          }}
          onConfirm={() => {
            save.mutate({
              value: estimate.embedding,
              confirmed: confirmedOf(estimate),
            });
          }}
        />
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
                  save.mutate({ value: null, confirmed: null });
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
