/**
 * The chat model of a machine agent (TASK-210.13). `GET /self` lists the
 * chat model of the definition first, and the default agent of the
 * machine takes the first model at each run. So the operator sees the
 * model here and can change it. A save is a definition change: the app
 * saves a machine version first.
 */
import {
  useMutation,
  useQueries,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, api } from "../../api/client";
import { machineChatKeys } from "../../api/machineChat";
import { agentQuery, keys, modelCatalogueQuery } from "../../api/queries";
import { PROVIDERS, type Agent, type CatalogueModel } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { noKey, usableFirst } from "../../components/modelKey";
import { StatusChip } from "../../components/ui";

/** The most models that the list shows at one time. */
const SHOWN = 30;

/** True when the machine harness may call the model. An older app sends
 * no `allowed_kinds`: then `allowed` decides. */
function forMachine(m: CatalogueModel): boolean {
  if (!m.price_known) return false;
  return m.allowed_kinds ? m.allowed_kinds.includes("machine") : m.allowed;
}

export function MachineChatModel({ agentId }: { agentId: string }) {
  const agent = useQuery(agentQuery(agentId));
  if (!agent.data) return null;
  return (
    <ChatModelPanel
      agent={agent.data}
      onReload={async () => {
        await agent.refetch();
      }}
    />
  );
}

function ChatModelPanel({
  agent,
  onReload,
}: {
  agent: Agent;
  onReload: () => Promise<void>;
}) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const chat = agent.definition.models.chat;
  const catalogues = useQueries({
    queries: PROVIDERS.map((p) => ({
      ...modelCatalogueQuery(p),
      // The catalogue of the current provider also gives the key state of
      // the current model (TASK-229).
      enabled: open || p === chat.provider,
    })),
  });
  const seen = new Set<string>();
  const models = catalogues
    .flatMap((c) => c.data?.models ?? [])
    .filter(forMachine)
    .filter((m) => {
      const key = `${m.provider}/${m.model}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  // The error of the first catalogue request that failed, if any.
  const catalogueError = catalogues.find((c) => c.error)?.error ?? null;
  const save = useMutation({
    mutationFn: (m: CatalogueModel) =>
      api.updateAgent(
        agent.id,
        {
          ...agent.definition,
          // The machine reads only the model key, not an effort.
          models: {
            ...agent.definition.models,
            chat: { provider: m.provider, model: m.model },
          },
        },
        agent.version,
      ),
    onSuccess: async (result) => {
      client.setQueryData(keys.agent(agent.id), result);
      setOpen(false);
      setQuery("");
      await client.invalidateQueries({
        queryKey: machineChatKeys.problems(agent.id),
      });
      await client.invalidateQueries({ queryKey: keys.agents });
    },
    onError: async (err) => {
      if (err instanceof ApiError && err.code === "version_conflict")
        await onReload();
    },
  });
  const loading = open && catalogues.some((c) => c.isPending);
  const q = query.trim().toLowerCase();
  const isCurrent = (m: CatalogueModel) =>
    m.provider === chat.provider && m.model === chat.model;
  const found = usableFirst(
    models.filter(
      (m) =>
        !q ||
        m.model.toLowerCase().includes(q) ||
        (m.name ?? "").toLowerCase().includes(q),
    ),
    isCurrent,
  ).slice(0, SHOWN);
  // The current model with no key: a run of the agent fails (TASK-229).
  const currentNoKey = catalogues
    .flatMap((c) => c.data?.models ?? [])
    .some((m) => isCurrent(m) && noKey(m));

  return (
    <div className="panel machine-model" data-path="models.chat">
      <h3>Chat model</h3>
      <p>
        <code>
          {chat.provider} / {chat.model}
        </code>{" "}
        {currentNoKey ? (
          <>
            <StatusChip tone="warning" title="No API key for this provider">
              No key
            </StatusChip>{" "}
          </>
        ) : null}
        <button
          type="button"
          aria-expanded={open}
          onClick={() => {
            setOpen(!open);
            save.reset();
          }}
        >
          {open ? "Cancel" : "Change"}
        </button>
      </p>
      {open ? (
        <>
          <p className="meta">
            The agent uses the new model from its next run.
          </p>
          <label className="model-search">
            <span className="visually-hidden">Search models</span>
            <input
              type="search"
              placeholder="Search models"
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
              }}
            />
          </label>
          {loading ? <p className="meta">Loading models…</p> : null}
          <ul className="model-list" aria-label="Models">
            {found.map((m) => {
              const current = isCurrent(m);
              const missing = noKey(m);
              return (
                <li key={`${m.provider}/${m.model}`}>
                  <button
                    type="button"
                    className={
                      missing
                        ? "menu-item model-row no-key"
                        : "menu-item model-row"
                    }
                    aria-pressed={current}
                    disabled={current || missing || save.isPending}
                    title={
                      missing
                        ? "No API key for this provider"
                        : (m.note ?? undefined)
                    }
                    onClick={() => {
                      save.mutate(m);
                    }}
                  >
                    <span className="menu-item-main">
                      <span className="menu-item-name">{m.model}</span>
                      <span className="menu-item-sub">
                        {missing ? "No key · " : ""}
                        {m.provider}
                        {m.tier ? ` · ${m.tier}` : ""}
                      </span>
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
          <ErrorMessage error={catalogueError} />
          {!loading && !catalogueError && found.length === 0 ? (
            <p className="meta">No allowed model matches.</p>
          ) : null}
        </>
      ) : null}
      <ErrorMessage error={save.error} />
    </div>
  );
}
