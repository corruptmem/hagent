import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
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
import { api } from "../api/client";
import { agentsQuery, costQuery, keys } from "../api/queries";
import { chatsQuery } from "../api/chats";
import { openPinsQuery, pinCounts } from "../api/pins";
import { roomsQuery } from "../api/rooms";
import { budgetsTodayQuery, type BudgetUse } from "../api/usage";
import { BudgetBar } from "../components/BudgetBar";
import { usd, used } from "../components/budget";
import { UnreadBadge } from "../components/UnreadBadge";
import { ChatList } from "./ChatList";
import { PinnedList } from "./PinnedList";
import { NewRoomDialog } from "./rooms/NewRoomDialog";
import { RoomRow } from "./rooms/RoomRow";
import { UnsupportedAgents } from "./UnsupportedAgents";
import { ago, formatCount, formatUsd, when } from "./inspect/format";
import type { AgentSummary } from "../api/types";
import { NewAgentButton } from "../harnesses/NewAgentButton";
import {
  newAgentHarness,
  useHarness,
  useHarnesses,
} from "../harnesses/descriptors";
import { ErrorMessage } from "../components/ErrorMessage";
import {
  Dialog,
  Icon,
  LazyDetails,
  Loading,
  PHONE_QUERY,
  PageHeader,
  StatusChip,
  TableWrap,
  useMediaQuery,
} from "../components/ui";
import {
  AGENTS_TEXT,
  CHATS_TEXT,
  BUDGET_TEXT,
  PIN_TEXT,
  ROOMS_TEXT,
  SUB_AGENTS,
} from "../help";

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

/** The count of the sub-agents below an agent, at each depth. */
function countBelow(id: string, tree: Children): number {
  return (tree.get(id) ?? []).reduce(
    (sum, child) => sum + 1 + countBelow(child.id, tree),
    0,
  );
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

/** The kind and the state of an agent as chips below its name (TASK-73). */
function AgentChips({ agent }: { agent: AgentSummary }) {
  // The title of the harness of the agent (TASK-208.3).
  const harness = useHarness(agent.kind);
  return (
    <span className="agent-chips">
      {harness ? <StatusChip>{harness.title}</StatusChip> : null}
      {harness && !harness.available ? (
        <StatusChip tone="warning" title={harness.unavailable_reason ?? ""}>
          Unavailable
        </StatusChip>
      ) : null}
      {agent.enabled ? <StatusChip tone="success">Live</StatusChip> : null}
      {agent.enabled ? null : <StatusChip>Disabled</StatusChip>}
    </span>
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

/**
 * The budget of an agent today (TASK-182): the bar of the chat status and
 * the used amount against the budget. A budget of 0 refuses each call: a
 * full bar and "No budget". No data gives a dash.
 */
function AgentBudget({ name, b }: { name: string; b: BudgetUse | undefined }) {
  if (!b) {
    return (
      <span className="muted" aria-label={BUDGET_TEXT.noDataLabel(name)}>
        {BUDGET_TEXT.noData}
      </span>
    );
  }
  const none = b.budget_usd <= 0;
  return (
    <span
      className="agent-budget"
      role="img"
      aria-label={
        none
          ? BUDGET_TEXT.noneLabel(name)
          : BUDGET_TEXT.label(name, usd(used(b)), usd(b.budget_usd))
      }
      title={BUDGET_TEXT.title}
    >
      <BudgetBar b={b} />
      <span className="num">
        {none ? BUDGET_TEXT.none : `${usd(used(b))} / ${usd(b.budget_usd)}`}
      </span>
    </span>
  );
}

/**
 * The empty agents list (TASK-231.2): an invitation to make the first
 * agent of the default harness. With no available harness, the button is
 * disabled.
 */
function NoAgents() {
  const main = newAgentHarness(useHarnesses().data);
  return (
    <div className="agents-empty">
      <span className="agents-empty-icon" aria-hidden="true">
        <Icon name="agents" size={40} />
      </span>
      <h2>{AGENTS_TEXT.emptyTitle}</h2>
      <p>{AGENTS_TEXT.emptyText}</p>
      {main ? (
        <Link
          to="/agents/new/$kind"
          params={{ kind: main.kind }}
          className="button primary"
        >
          {AGENTS_TEXT.emptyAction}
        </Link>
      ) : (
        <button type="button" className="primary" disabled>
          {AGENTS_TEXT.emptyAction}
        </button>
      )}
    </div>
  );
}

/** The agents list: create, copy, turn on or off, and delete.
 *
 * The table lists the agents that the user or the app created. Each row
 * shows the sub-agents below the agent as a tree (task-51.5); their parent
 * agent manages them.
 *
 * On a phone, the agents and the rooms are a list of chats (TASK-267.3), and the
 * table is in a closed section below it. On a wide window, the rooms are an own
 * list above the table (TASK-268.3).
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
    mutationFn: (agent: AgentSummary) => api.deleteAgent(agent.id),
    onSuccess: async () => {
      setDeleting(null);
      await refresh();
    },
    onError,
  });

  const children = useMemo(() => childrenOf(agents.data ?? []), [agents.data]);
  // The cost of each agent today (task-56). The list works without it.
  const cost = useQuery(costQuery(1, ""));
  // Without the data of the newest load, the list does not say "$0" or an
  // old amount.
  const costKnown = cost.isSuccess;
  const today = useMemo(
    () =>
      new Map(
        (cost.data?.by_agent ?? []).map((row) => [row.agent_id ?? "", row]),
      ),
    [cost.data],
  );
  // The budget of each agent today (TASK-182), in one request. The list
  // works without it.
  const budgetsData = useQuery(budgetsTodayQuery()).data;
  const budgets = useMemo(
    () =>
      new Map<string, BudgetUse>(
        (budgetsData?.agents ?? []).map((row) => [row.agent_id, row]),
      ),
    [budgetsData],
  );
  // The open pins per agent (TASK-158). The list works without them.
  const openPins = useQuery(openPinsQuery());
  const pinned = useMemo(() => pinCounts(openPins.data?.pins), [openPins.data]);
  // The newest messages and the unread counts (TASK-267.3). The list works
  // without them.
  const phone = useMediaQuery(PHONE_QUERY);
  const chats = useQuery(chatsQuery());
  // The rooms (TASK-268.3). They can exist with no agent.
  const roomsList = useInfiniteQuery(roomsQuery());
  const rooms = Array.from(
    new Map(
      roomsList.data?.pages.flatMap((page) =>
        page.items.map((room) => [room.id, room] as const),
      ),
    ).values(),
  );
  const moreRooms = roomsList.hasNextPage ? (
    <button
      type="button"
      disabled={roomsList.isFetching}
      onClick={() => {
        void roomsList.fetchNextPage();
      }}
    >
      {ROOMS_TEXT.more}
    </button>
  ) : null;
  const [newRoom, setNewRoom] = useState(false);
  const unread = useMemo(
    () => new Map((chats.data ?? []).map((c) => [c.agent_id, c.unread])),
    [chats.data],
  );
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
              <UnreadBadge count={unread.get(info.row.original.id) ?? 0} />
              {info.row.original.parent_agent_id ? (
                <>
                  {" "}
                  <StatusChip tone="info" title={SUB_AGENTS.title}>
                    {SUB_AGENTS.mark}
                  </StatusChip>
                </>
              ) : null}
              <AgentChips agent={info.row.original} />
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
            if (!costKnown) {
              return (
                <span
                  className="muted"
                  aria-label={AGENTS_TEXT.costNoData(info.row.original.name)}
                >
                  {BUDGET_TEXT.noData}
                </span>
              );
            }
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
        column.display({
          id: "budget",
          header: BUDGET_TEXT.header,
          cell: (info) => (
            <AgentBudget
              name={info.row.original.name}
              b={budgets.get(info.row.original.id)}
            />
          ),
        }),
        column.accessor("version", { header: "Version", sortFn: "basic" }),
        column.accessor((row) => row.updated_at, {
          id: "updated_at",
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
    [toggle, copy, children, today, costKnown, budgets, pinned, unread],
  );

  const table = useTable({
    features,
    columns,
    data: topLevel,
    initialState: { sorting: [{ id: "name", desc: false }] },
  });

  const agentTable = (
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
  );

  return (
    <section className="agents-home">
      <PageHeader
        title="Agents"
        count={
          agents.data ? (
            <>
              <span aria-hidden="true">{agents.data.length}</span>
              <span className="visually-hidden">
                {AGENTS_TEXT.count(agents.data.length)}
              </span>
            </>
          ) : null
        }
      >
        <button
          type="button"
          onClick={() => {
            setNewRoom(true);
          }}
        >
          {ROOMS_TEXT.create}
        </button>
        <NewAgentButton />
      </PageHeader>
      <ErrorMessage
        error={agents.error ?? actionError ?? roomsList.error ?? cost.error}
      />
      {phone && agents.data?.length ? null : <PinnedList />}
      {newRoom ? (
        <NewRoomDialog
          agents={agents.data ?? []}
          onClose={() => {
            setNewRoom(false);
          }}
        />
      ) : null}
      {rooms.length > 0 && !(phone && agents.data?.length) ? (
        <section className="rooms-home" aria-labelledby="rooms-home-title">
          <h2 id="rooms-home-title">{ROOMS_TEXT.list}</h2>
          <ul className="chat-list" aria-label={ROOMS_TEXT.list}>
            {rooms.map((room) => (
              <RoomRow key={room.id} room={room} />
            ))}
          </ul>
          {moreRooms}
        </section>
      ) : null}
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
                className="danger"
                disabled={remove.isPending}
                onClick={() => {
                  remove.mutate(deleting);
                }}
              >
                Delete agent
              </button>
            </>
          }
        >
          <p>
            Delete <strong>{deleting.name}</strong>? Its versions stay in the
            history.
          </p>
          {countBelow(deleting.id, children) > 0 ? (
            <p>{AGENTS_TEXT.subAgentsGo(countBelow(deleting.id, children))}</p>
          ) : null}
        </Dialog>
      ) : null}
      {agents.isPending ? (
        <Loading />
      ) : agents.isError ? null : agents.data.length === 0 ? (
        <NoAgents />
      ) : phone ? (
        <>
          <ChatList
            agents={agents.data}
            chats={chats.data}
            rooms={rooms}
            pins={pinned}
          />
          {moreRooms}
          <ErrorMessage error={chats.error} />
          <PinnedList />
          <LazyDetails className="agents-manage" summary={CHATS_TEXT.manage}>
            {() => agentTable}
          </LazyDetails>
        </>
      ) : (
        agentTable
      )}
      <UnsupportedAgents />
    </section>
  );
}
