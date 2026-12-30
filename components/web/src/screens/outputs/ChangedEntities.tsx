import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { changedQuery, type ChangedTarget } from "../../api/changedEntities";
import { haCatalogQuery } from "../../api/machinePermissions";
import type { CatalogEntity } from "../../api/types";
import { formatDate } from "../../components/dateTime";
import { ErrorMessage } from "../../components/ErrorMessage";
import { nameText } from "../../components/plainText";
import { Loading, StatusChip } from "../../components/ui";
import {
  callResult,
  changedKey,
  targetLabel,
  validTime,
} from "./changedFormat";
import { ChangedHistory } from "./InlineHistory";

/**
 * The section "Entities the agent changed" (TASK-245): the HA entities
 * that the service calls of the agent changed in the window of the app
 * (7 days), newest first. A call of an agent in testing mode has
 * the mark "would change". The name
 * and the current state come from the HA catalogue. The section is
 * collapsed at first, and the app reads the list only while it is open
 * (the list reads many audit rows). A press on a row opens its calls
 * directly below it.
 */

function timeText(at: string, now = Date.now()): string {
  if (!validTime(at)) return "unknown time";
  const date = new Date(at);
  return now - date.getTime() < 86_400_000
    ? formatDate(date, "clock")
    : formatDate(date, "dayMonth");
}

function countText(count: number, days: number): string {
  const word = count === 1 ? "entity" : "entities";
  return `${String(count)} ${word} in ${String(days)} days`;
}

export function ChangedEntities({
  agentId,
  selected: selectedProp,
  onSelect: onSelectProp,
}: {
  agentId: string;
  /** The open row of the panel (one open at a time), or null. */
  selected?: string | null;
  onSelect?: (key: string | null) => void;
}) {
  const [own, setOwn] = useState<string | null>(null);
  const selected = selectedProp === undefined ? own : selectedProp;
  const onSelect = onSelectProp ?? setOwn;
  const [open, setOpen] = useState(false);
  const list = useInfiniteQuery({
    ...changedQuery(agentId),
    enabled: open,
  });
  const items = list.data?.pages.flatMap((p) => p.items) ?? [];
  const head = list.data?.pages[0];
  const catalog = useQuery({
    ...haCatalogQuery(),
    enabled: items.some((i) => i.entity_id !== null),
  });
  const states = new Map(catalog.data?.entities.map((e) => [e.entity_id, e]));
  return (
    <section
      className="machine-output-section"
      aria-label="Entities the agent changed"
    >
      <details
        onToggle={(event) => {
          setOpen(event.currentTarget.open);
        }}
      >
        <summary>
          <span className="machine-output-section-name">
            Entities the agent changed
          </span>
          {head ? (
            <span className="machine-output-device-sub">
              {countText(head.total, head.days)}
            </span>
          ) : null}
        </summary>
        <ErrorMessage error={list.error} />
        {!open ? null : list.isPending ? (
          <Loading />
        ) : items.length === 0 ? (
          list.isError ? null : (
            <p className="muted">
              The agent changed no entity in the last {String(head?.days ?? 7)}{" "}
              days.
            </p>
          )
        ) : (
          <ul aria-label="Entities the agent changed">
            {items.map((item) => {
              const key = changedKey(item);
              return (
                <ChangedRow
                  key={key}
                  agentId={agentId}
                  item={item}
                  found={
                    item.entity_id ? states.get(item.entity_id) : undefined
                  }
                  open={selected === key}
                  onToggle={() => {
                    onSelect(selected === key ? null : key);
                  }}
                  onClose={() => {
                    onSelect(null);
                  }}
                />
              );
            })}
          </ul>
        )}
        {list.hasNextPage ? (
          <p className="muted">
            {String(items.length)} of {String(head?.total ?? items.length)}{" "}
            <button
              type="button"
              className="link"
              disabled={list.isFetchingNextPage}
              onClick={() => {
                void list.fetchNextPage();
              }}
            >
              Show more entities
            </button>
          </p>
        ) : null}
        {head?.truncated ? (
          <p className="muted">
            The window holds more calls than the app reads. The list shows the
            newest.
          </p>
        ) : null}
        <ErrorMessage error={catalog.error} />
      </details>
    </section>
  );
}

function ChangedRow({
  agentId,
  item,
  found,
  open,
  onToggle,
  onClose,
}: {
  agentId: string;
  item: ChangedTarget;
  found: CatalogEntity | undefined;
  open: boolean;
  onToggle: () => void;
  onClose: () => void;
}) {
  const name = found?.name ?? item.entity_id ?? targetLabel(item.target);
  const [result, tone] = callResult({
    status: item.last_status,
    would_change: item.would_change,
  });
  return (
    <li className="machine-output-row" data-open={open || undefined}>
      <button
        type="button"
        className="machine-output-open"
        aria-expanded={open}
        aria-label={`${name}: ${open ? "hide" : "show"} the calls`}
        onClick={onToggle}
      >
        <span className="machine-output-text">
          <span className="machine-output-name">{nameText(name, 120)}</span>
          <code>{item.target}</code>
          <span className="machine-output-time">
            {nameText(item.last_service, 80)} · {timeText(item.last_at)}
            {item.last_target_count != null
              ? ` · ${String(item.last_target_count)} targets (partial list)`
              : null}
          </span>
        </span>
        <span className="machine-output-state">
          {item.entity_id ? (
            <span className="machine-output-value">
              {found?.state == null ? "unknown" : nameText(found.state, 60)}
            </span>
          ) : null}
          <StatusChip tone={tone}>{result}</StatusChip>
        </span>
      </button>
      {open ? (
        <ChangedHistory
          agentId={agentId}
          target={item.target}
          source={item.source}
          title={name}
          onClose={onClose}
        />
      ) : null}
    </li>
  );
}
