import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Intro } from "../components/helpText";
import {
  createColumnHelper,
  createSortedRowModel,
  rowSortingFeature,
  sortFn_alphanumeric,
  sortFn_basic,
  tableFeatures,
  useTable,
} from "@tanstack/react-table";
import { Link, useNavigate } from "@tanstack/react-router";
import { useMemo, useState } from "react";
import { ApiError, api } from "../api/client";
import { agentsQuery, approvalsQuery, costQuery, keys } from "../api/queries";
import { openPinsQuery, pinCounts } from "../api/pins";
import { PinnedList } from "./PinnedList";
import { ago, formatCount, formatUsd, when } from "./inspect/format";
import type { AgentSummary, DeleteChoice } from "../api/types";
import { ErrorMessage } from "../components/ErrorMessage";
import {
  Dialog,
  EmptyState,
  Icon,
  Loading,
  PageHeader,
  StatusChip,
  TableWrap,
} from "../components/ui";
import { NOTES, OPERATOR_TEXT, PIN_TEXT, SUB_AGENTS } from "../help";

const features = tableFeatures({
  rowSortingFeature,
  sortedRowModel: createSortedRowModel(),
  sortFns: { alphanumeric: sortFn_alphanumeric, basic: sortFn_basic },
});
const column = createColumnHelper<typeof features, AgentSummary>();

function sortMark(sorted: false | "asc" | "desc"): string {
  if (sorted === "asc") return " ▲";
  if (sorted === "desc") return " ▼";
  return "";
}

/** The sub-agents of each agent that has some (task-51.5). */
type Children = Map<string, AgentSummary[]>;

function childrenOf(agents: AgentSummary[]): Children {
  const ids = new Set(agents.map((a) => a.id));
  const found: Children = new Map();
  for (const agent of agents) {
    const parent = agent.parent_agent_id;
    if (parent && ids.has(parent)) {
      const list = found.get(parent) ?? [];
      list.push(agent);
      found.set(parent, list);
    }
  }
  for (const list of found.values()) {
    list.sort((a, b) => a.name.localeCompare(b.name));
  }
  return found;
}

/** The sub-agents below an agent, as a nested list of links. */
function SubAgentTree({
  agent,
  tree,
}: {
  agent: AgentSummary;
  tree: Children;
}) {
  const list = tree.get(agent.id);
  if (!list) return null;
  return (
    <ul className="agent-tree" aria-label={SUB_AGENTS.treeLabel(agent.name)}>
      {list.map((child) => (
        <li key={child.id}>
          <Link
            to="/agents/$agentId/chat"
            params={{ agentId: child.id }}
            search={{}}
          >
            {child.name}
          </Link>{" "}
          <StatusChip tone="info" title={SUB_AGENTS.title}>
            {SUB_AGENTS.mark}
          </StatusChip>
          {child.enabled ? null : (
            <>
              {" "}
              <StatusChip>{SUB_AGENTS.off}</StatusChip>
            </>
          )}
          <SubAgentTree agent={child} tree={tree} />
        </li>
      ))}
    </ul>
  );
}

/**
 * The kind, mode and state of an agent as chips below its name (TASK-73).
 * An older app sends no kind or mode: then the list shows only the state.
 */
function AgentChips({ agent }: { agent: AgentSummary }) {
  const kind =
    agent.kind === "code"
      ? "Code"
      : agent.kind === "pipeline"
        ? "Pipeline"
        : null;
  return (
    <span className="agent-chips">
      {kind ? <StatusChip>{kind}</StatusChip> : null}
      {agent.mode === "shadow" ? (
        <StatusChip tone="warning" title={NOTES.shadowMode}>
          Shadow
        </StatusChip>
      ) : agent.mode === "live" && agent.enabled ? (
        <StatusChip tone="success">Live</StatusChip>
      ) : null}
      {agent.enabled ? null : <StatusChip>Disabled</StatusChip>}
    </span>
  );
}

/** The attention marker of an agent with requests that wait for the
 * operator (TASK-86): a link to its Requests tab. */
function WaitingMarker({ agentId, count }: { agentId: string; count: number }) {
  if (count === 0) return null;
  return (
    <Link
      to="/agents/$agentId/requests"
      params={{ agentId }}
      search={{}}
      className="waiting-marker"
      aria-label={OPERATOR_TEXT.waiting(count)}
    >
      <StatusChip tone="warning">{OPERATOR_TEXT.marker(count)}</StatusChip>
    </Link>
  );
}

/** The badge of an agent with open pins (TASK-158): a link to its chat. */
function PinMarker({ agentId, count }: { agentId: string; count: number }) {
  if (count === 0) return null;
  return (
    <Link
      to="/agents/$agentId/chat"
      params={{ agentId }}
      search={{}}
      className="waiting-marker"
      aria-label={PIN_TEXT.waiting(count)}
    >
      <StatusChip tone="warning">{PIN_TEXT.marker(count)}</StatusChip>
    </Link>
  );
}

/** The agents list: create, copy, turn on or off, and delete.
 *
 * The table lists the agents that the user or the app created. Each row
 * shows the sub-agents below the agent as a tree (task-51.5); their parent
 * agent manages them.
 */
export function AgentsList() {
  const client = useQueryClient();
  const navigate = useNavigate();
  const agents = useQuery(agentsQuery());
  const [deleting, setDeleting] = useState<AgentSummary | null>(null);
  const [actionError, setActionError] = useState<unknown>(null);

  const refresh = () => client.invalidateQueries({ queryKey: keys.agents });
  const onError = (err: unknown) => {
    setActionError(err);
  };

  const { mutate: toggle } = useMutation({
    mutationFn: (a: AgentSummary) => api.setEnabled(a.id, !a.enabled),
    onSuccess: refresh,
    onError,
  });
  const { mutate: copy } = useMutation({
    mutationFn: (a: AgentSummary) => api.copyAgent(a.id),
    onSuccess: async (agent) => {
      await refresh();
      await navigate({ to: "/agents/$agentId", params: { agentId: agent.id } });
    },
    onError,
  });
  const remove = useMutation({
    mutationFn: ({
      agent,
      choice,
    }: {
      agent: AgentSummary;
      choice: DeleteChoice;
    }) => api.deleteAgent(agent.id, choice),
    onSuccess: async () => {
      setDeleting(null);
      await refresh();
    },
    onError,
  });

  const children = useMemo(() => childrenOf(agents.data ?? []), [agents.data]);
  // The cost of each agent today (task-56). The list works without it.
  const cost = useQuery(costQuery(1, ""));
  const today = useMemo(
    () =>
      new Map(
        (cost.data?.by_agent ?? []).map((row) => [row.agent_id ?? "", row]),
      ),
    [cost.data],
  );
  // The requests that wait for the operator, per agent (TASK-86): the
  // attention marker of each row. The list works without it.
  const pending = useQuery(approvalsQuery("pending"));
  const waiting = useMemo(() => {
    const counts = new Map<string, number>();
    for (const item of pending.data?.approvals ?? []) {
      counts.set(item.agent_id, (counts.get(item.agent_id) ?? 0) + 1);
    }
    return counts;
  }, [pending.data]);
  // The open pins per agent (TASK-158). The list works without them.
  const openPins = useQuery(openPinsQuery());
  const pinned = useMemo(() => pinCounts(openPins.data?.pins), [openPins.data]);
  const topLevel = useMemo(() => {
    const ids = new Set((agents.data ?? []).map((a) => a.id));
    return (agents.data ?? []).filter(
      (a) => !a.parent_agent_id || !ids.has(a.parent_agent_id),
    );
  }, [agents.data]);

  // Stable columns keep the cell elements mounted between renders.
  const columns = useMemo(
    () =>
      column.columns([
        column.accessor("enabled", {
          header: "Enabled",
          sortFn: "basic",
          cell: (info) => (
            <label className="switch">
              <input
                type="checkbox"
                aria-label={`Enabled: ${info.row.original.name}`}
                checked={info.getValue()}
                onChange={() => {
                  toggle(info.row.original);
                }}
              />
            </label>
          ),
        }),
        column.accessor("name", {
          header: "Name",
          sortFn: "alphanumeric",
          cell: (info) => (
            <>
              <Link
                to="/agents/$agentId/chat"
                params={{ agentId: info.row.original.id }}
                search={{}}
                className="agent-name"
              >
                {info.getValue()}
              </Link>
              {info.row.original.parent_agent_id ? (
                <>
                  {" "}
                  <StatusChip tone="info" title={SUB_AGENTS.title}>
                    {SUB_AGENTS.mark}
                  </StatusChip>
                </>
              ) : null}
              <AgentChips agent={info.row.original} />
              <WaitingMarker
                agentId={info.row.original.id}
                count={waiting.get(info.row.original.id) ?? 0}
              />
              <PinMarker
                agentId={info.row.original.id}
                count={pinned.get(info.row.original.id) ?? 0}
              />
              <SubAgentTree agent={info.row.original} tree={children} />
            </>
          ),
        }),
        column.display({
          id: "today",
          header: "Cost today",
          cell: (info) => {
            const row = today.get(info.row.original.id);
            return (
              <span className="num">
                {row ? formatUsd(row.cost_usd) : "$0"}
                {row ? (
                  <span className="muted">
                    {" "}
                    · {formatCount(row.calls)} calls
                  </span>
                ) : null}
              </span>
            );
          },
        }),
        column.accessor("version", { header: "Version", sortFn: "basic" }),
        column.accessor((row) => row.changed_at ?? row.updated_at, {
          id: "changed_at",
          header: "Changed",
          sortFn: "alphanumeric",
          cell: (info) => (
            <time dateTime={info.getValue()} title={when(info.getValue())}>
              {ago(info.getValue())}
            </time>
          ),
        }),
        column.display({
          id: "actions",
          header: "",
          cell: (info) => (
            <span className="actions row-icons">
              <button
                type="button"
                className="small icon-button"
                aria-label="Copy"
                title={`Copy ${info.row.original.name}`}
                onClick={() => {
                  copy(info.row.original);
                }}
              >
                <Icon name="copy" />
              </button>
              <button
                type="button"
                className="small icon-button"
                aria-label="Delete"
                title={`Delete ${info.row.original.name}`}
                onClick={() => {
                  setActionError(null);
                  setDeleting(info.row.original);
                }}
              >
                <Icon name="trash" />
              </button>
            </span>
          ),
        }),
      ]),
    [toggle, copy, children, today, waiting, pinned],
  );

  const table = useTable({
    features,
    columns,
    data: topLevel,
    initialState: { sorting: [{ id: "name", desc: false }] },
  });

  return (
    <section>
      <PageHeader title="Agents">
        <Link to="/agents/new" className="button primary">
          New agent
        </Link>
      </PageHeader>
      <Intro id="agents" />
      <ErrorMessage error={agents.error ?? actionError} />
      <PinnedList />
      {deleting ? (
        <Dialog
          label="Delete agent"
          onClose={() => {
            setDeleting(null);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setDeleting(null);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => {
                  remove.mutate({ agent: deleting, choice: "keep" });
                }}
              >
                Delete agent, keep store
              </button>
              <button
                type="button"
                className="danger"
                onClick={() => {
                  remove.mutate({ agent: deleting, choice: "delete" });
                }}
              >
                Delete agent and store
              </button>
            </>
          }
        >
          <p>
            Delete <strong>{deleting.name}</strong>? Its versions stay in the
            history. What happens to its private store
            {deleting.private_store ? ` (${deleting.private_store.name})` : ""}?
          </p>
          {actionError instanceof ApiError &&
          actionError.code === "private_store_in_use" ? (
            <p className="muted">
              Other agents attach the private store. Keep it instead.
            </p>
          ) : null}
        </Dialog>
      ) : null}
      {agents.isPending ? (
        <Loading />
      ) : agents.isError ? null : agents.data.length === 0 ? (
        <EmptyState>No agents yet.</EmptyState>
      ) : (
        <TableWrap>
          <table className="data cards" aria-label="Agents">
            <thead>
              {table.getHeaderGroups().map((group) => (
                <tr key={group.id}>
                  {group.headers.map((header) => (
                    <th key={header.id}>
                      {header.column.getCanSort() ? (
                        <button
                          type="button"
                          className="link"
                          onClick={header.column.getToggleSortingHandler()}
                        >
                          <table.FlexRender header={header} />
                          {sortMark(header.column.getIsSorted())}
                        </button>
                      ) : (
                        <table.FlexRender header={header} />
                      )}
                    </th>
                  ))}
                </tr>
              ))}
            </thead>
            <tbody>
              {table.getRowModel().rows.map((row) => (
                <tr key={row.id}>
                  {row.getAllCells().map((cell) => (
                    <td
                      key={cell.id}
                      className={`col-${cell.column.id}`}
                      data-label={
                        typeof cell.column.columnDef.header === "string"
                          ? cell.column.columnDef.header
                          : undefined
                      }
                    >
                      <table.FlexRender cell={cell} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </section>
  );
}
