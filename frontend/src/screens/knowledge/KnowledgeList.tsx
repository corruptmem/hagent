import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BUILTIN } from "../../help";
import { HelpText, Intro } from "../../components/helpText";
import { helpId } from "../../components/helpProps";
import { STORE_FIELDS } from "../../help";
import { Link, useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import { api } from "../../api/client";
import { keys, storesQuery } from "../../api/queries";
import type { AgentKind, Store } from "../../api/types";
import { useHarness, useStoreHarnesses } from "../../harnesses/descriptors";
import { ErrorMessage } from "../../components/ErrorMessage";
import { formatBytes } from "../../components/format";
import {
  EmptyState,
  Loading,
  PageHeader,
  StatusChip,
  TableWrap,
  usePhoneLayout,
} from "../../components/ui";

/** The type of the agents that can use a store, for example "Code". */
export function StoreType({ store }: { store: Store }) {
  const harness = useHarness(store.agent_kind ?? undefined);
  return <>{harness?.title ?? store.agent_kind ?? "–"}</>;
}

/** The agents that attach a store, as links. */
export function AttachedAgents({ store }: { store: Store }) {
  if (store.attached.length === 0)
    return <span className="muted">No agent</span>;
  return (
    <ul className="attached">
      {store.attached.map((a) => (
        <li key={a.agent_id}>
          <Link to="/agents/$agentId" params={{ agentId: a.agent_id }}>
            {a.agent_name}
          </Link>{" "}
          <span className="muted">
            {a.access}
            {a.inject_main ? ", main file" : ""}
          </span>
        </li>
      ))}
    </ul>
  );
}

/**
 * The store list of `kind`, or of each agent type: each store with its size and its agents, and a create
 * form. A phone and the side panel of the chat show a card for each store,
 * not the wide table (TASK-183).
 */
export function KnowledgeList({ kind }: { kind?: AgentKind }) {
  const stores = useQuery({
    ...storesQuery(),
    select: (all) =>
      kind === undefined ? all : all.filter((s) => s.agent_kind === kind),
  });
  const phone = usePhoneLayout();
  const [creating, setCreating] = useState(false);

  return (
    <section>
      <PageHeader title="Knowledge">
        <button
          type="button"
          className="primary"
          onClick={() => {
            setCreating(true);
          }}
        >
          New store
        </button>
      </PageHeader>
      <Intro id="knowledge" />
      {creating ? (
        <CreateStore
          initial={kind}
          onClose={() => {
            setCreating(false);
          }}
        />
      ) : null}
      <ErrorMessage error={stores.error} />
      {stores.isPending ? (
        <Loading />
      ) : stores.isError ? null : stores.data.length === 0 ? (
        <EmptyState>No stores yet.</EmptyState>
      ) : phone ? (
        <ul className="data-cards" aria-label="Stores">
          {stores.data.map((store) => (
            <li key={store.id}>
              <StoreCard store={store} />
            </li>
          ))}
        </ul>
      ) : (
        <TableWrap>
          <table className="data">
            <thead>
              <tr>
                <th>Name</th>
                <th>Agent type</th>
                <th>Description</th>
                <th>Size</th>
                <th>Files</th>
                <th>Documents</th>
                <th>Attached to</th>
              </tr>
            </thead>
            <tbody>
              {stores.data.map((store) => (
                <tr key={store.id}>
                  <td>
                    <StoreName store={store} />
                  </td>
                  <td>
                    <StoreType store={store} />
                  </td>
                  <td>{store.description}</td>
                  <td>
                    {formatBytes(store.size)} of {formatBytes(store.size_limit)}
                  </td>
                  <td>{store.files}</td>
                  <td>{store.documents}</td>
                  <td>
                    <AttachedAgents store={store} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </section>
  );
}

/** The name of a store as a link, with its marks. */
function StoreName({ store }: { store: Store }) {
  return (
    <>
      <Link to="/knowledge/$storeId" params={{ storeId: store.id }}>
        {store.name}
      </Link>
      {store.builtin ? (
        <StatusChip tone="info" title={BUILTIN.store}>
          {BUILTIN.mark}
        </StatusChip>
      ) : null}
      {store.private ? <StatusChip tone="info">private</StatusChip> : null}
      {store.copy_of ? <StatusChip tone="info">copy</StatusChip> : null}
    </>
  );
}

/** One store as a card, for a phone and the side panel. */
function StoreCard({ store }: { store: Store }) {
  return (
    <article className="data-card" aria-label={store.name}>
      <div className="data-card-head">
        <StoreName store={store} />
      </div>
      {store.description ? (
        <p className="data-card-main">{store.description}</p>
      ) : null}
      <dl className="data-card-facts">
        <div>
          <dt>Agent type</dt>
          <dd>
            <StoreType store={store} />
          </dd>
        </div>
        <div>
          <dt>Size</dt>
          <dd>
            {formatBytes(store.size)} of {formatBytes(store.size_limit)}
          </dd>
        </div>
        <div>
          <dt>Files</dt>
          <dd>{store.files}</dd>
        </div>
        <div>
          <dt>Documents</dt>
          <dd>{store.documents}</dd>
        </div>
        <div>
          <dt>Attached to</dt>
          <dd>
            <AttachedAgents store={store} />
          </dd>
        </div>
      </dl>
    </article>
  );
}

function CreateStore({
  initial,
  onClose,
}: {
  initial: AgentKind | undefined;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const harnesses = useStoreHarnesses();
  // The first type of the New agent button that has stores.
  const first = [...harnesses].sort(
    (a, b) => a.new_agent_order - b.new_agent_order,
  )[0];
  const [chosen, setChosen] = useState(initial);
  const kind = chosen ?? first?.kind;
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [limit, setLimit] = useState("");
  const create = useMutation({
    mutationFn: (agentKind: AgentKind) =>
      api.createStore({
        name: name.trim(),
        agent_kind: agentKind,
        description,
        ...(limit ? { size_limit: Number(limit) } : {}),
      }),
    onSuccess: async (store) => {
      await client.invalidateQueries({ queryKey: keys.stores });
      onClose();
      await navigate({
        to: "/knowledge/$storeId",
        params: { storeId: store.id },
      });
    },
  });
  return (
    <form
      className="panel"
      aria-label="New store"
      onSubmit={(e) => {
        e.preventDefault();
        if (kind) create.mutate(kind);
      }}
    >
      <div className="field">
        <label htmlFor="store-name">{STORE_FIELDS.name.label}</label>
        <input
          id="store-name"
          aria-describedby={helpId("store.name")}
          value={name}
          onChange={(e) => {
            setName(e.target.value);
          }}
        />
        <HelpText path="store.name" text={STORE_FIELDS.name} />
      </div>
      <div className="field">
        <label htmlFor="store-kind">{STORE_FIELDS.agent_kind.label}</label>
        <select
          id="store-kind"
          aria-describedby={helpId("store.agent_kind")}
          value={kind ?? ""}
          onChange={(e) => {
            setChosen(e.target.value);
          }}
        >
          {harnesses.map((h) => (
            <option key={h.kind} value={h.kind}>
              {h.title}
            </option>
          ))}
        </select>
        <HelpText path="store.agent_kind" text={STORE_FIELDS.agent_kind} />
      </div>
      <div className="field">
        <label htmlFor="store-description">
          {STORE_FIELDS.description.label}
        </label>
        <textarea
          id="store-description"
          aria-describedby={helpId("store.description")}
          rows={2}
          value={description}
          onChange={(e) => {
            setDescription(e.target.value);
          }}
        />
        <HelpText path="store.description" text={STORE_FIELDS.description} />
      </div>
      <div className="field">
        <label htmlFor="store-limit">{STORE_FIELDS.size_limit.label}</label>
        <input
          id="store-limit"
          aria-describedby={helpId("store.size_limit")}
          type="number"
          min={1000}
          placeholder="Default"
          value={limit}
          onChange={(e) => {
            setLimit(e.target.value);
          }}
        />
        <HelpText path="store.size_limit" text={STORE_FIELDS.size_limit} />
      </div>
      <ErrorMessage error={create.error} />
      <button
        type="submit"
        className="primary"
        disabled={!name.trim() || !kind || create.isPending}
        aria-busy={create.isPending}
      >
        Create store
      </button>{" "}
      <button type="button" onClick={onClose}>
        Cancel
      </button>
    </form>
  );
}
