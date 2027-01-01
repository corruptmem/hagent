/**
 * The history of the definition (TASK-293.6): each version with its time,
 * cause and person, the fields that differ from another version, and a
 * restore that names each permission that comes back.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { ApiError, api } from "../../../api/client";
import {
  agentQuery,
  diffQuery,
  keys,
  versionsQuery,
} from "../../../api/queries";
import type { Agent, VersionSummary } from "../../../api/types";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { Loading, StatusChip } from "../../../components/ui";
import { HISTORY_TEXT as TEXT } from "../../../help";
import { Fields } from "../../../history/ComparisonView";
import { compareDefinitions } from "../../../history/definitionChanges";
import { RestoreDialog } from "../../../history/RestoreDialog";
import { useNames } from "../../../history/useNames";
import { DefinitionRows } from "../../../screens/definition/DefinitionView";
import { useHarness } from "../../descriptors";
import { Actor } from "../PersonName";
import type { PanelProps } from "./registry";

/** The versions that show before "Show older". */
const SHOWN = 20;

export default function HistoryPanel({ agentId }: PanelProps) {
  const agent = useQuery(agentQuery(agentId));
  const harness = useHarness(agent.data?.definition.kind);
  const versions = useQuery(versionsQuery(agentId));
  const [open, setOpen] = useState<number | null>(null);
  const [restore, setRestore] = useState<number | null>(null);
  const [count, setCount] = useState(SHOWN);
  const error = agent.error ?? versions.error;
  if (!agent.data || !versions.data)
    return error ? <ErrorMessage error={error} /> : <Loading />;
  return (
    <div className="machine-history">
      <ErrorMessage error={error} />
      <ul className="machine-rows" aria-label="Definition versions">
        {versions.data.slice(0, count).map((v) => (
          <li key={v.version}>
            <button
              type="button"
              className="history-row"
              aria-expanded={open === v.version}
              onClick={() => {
                setOpen(open === v.version ? null : v.version);
              }}
            >
              <span className="history-head">
                <strong>Version {v.version}</strong>
                {v.version === agent.data.version ? (
                  <StatusChip tone="info">{TEXT.current}</StatusChip>
                ) : null}
                <time className="meta" dateTime={v.created_at}>
                  {formatDate(v.created_at)}
                </time>
              </span>
              <span className="meta">
                {TEXT.causes[v.change]}
                {v.source_version === null ? "" : TEXT.from(v.source_version)}
                {" · "}
                <Actor of={v} />
              </span>
            </button>
            {v.note ? <p className="meta">{nameText(v.note, 2000)}</p> : null}
            {open === v.version ? (
              <Opened
                agent={agent.data}
                version={v}
                versions={versions.data}
                onRestore={() => {
                  setRestore(v.version);
                }}
              />
            ) : null}
          </li>
        ))}
      </ul>
      {versions.data.length > count ? (
        <button
          type="button"
          onClick={() => {
            setCount(count + SHOWN);
          }}
        >
          {TEXT.older}
        </button>
      ) : null}
      {restore === null ? null : (
        <RestoreVersion
          agentId={agentId}
          version={restore}
          onClose={() => {
            setRestore(null);
          }}
        />
      )}
      <details className="definition-section">
        <summary>Current definition</summary>
        <DefinitionRows agent={agent.data} harness={harness} />
      </details>
    </div>
  );
}

/** The fields that differ from another version, and the restore. */
function Opened({
  agent,
  version,
  versions,
  onRestore,
}: {
  agent: Agent;
  version: VersionSummary;
  versions: VersionSummary[];
  onRestore: () => void;
}) {
  const others = versions.filter(
    (v) => v.version !== version.version && v.loads !== false,
  );
  const before =
    others.find((v) => v.version < version.version) ?? others.at(-1);
  const [chosen, setChosen] = useState<number | null>(null);
  const other = chosen ?? before?.version ?? null;
  if (version.loads === false) return <p className="meta">{TEXT.unreadable}</p>;
  return (
    <div className="history-opened">
      {other === null ? (
        <p className="meta">{TEXT.first}</p>
      ) : (
        <>
          <label className="history-compare">
            {TEXT.compareWith}
            <select
              value={other}
              onChange={(e) => {
                setChosen(Number(e.target.value));
              }}
            >
              {others.map((v) => (
                <option key={v.version} value={v.version}>
                  Version {v.version}
                </option>
              ))}
            </select>
          </label>
          <Differences
            agentId={agent.id}
            from={Math.min(other, version.version)}
            to={Math.max(other, version.version)}
          />
        </>
      )}
      {version.version === agent.version ? null : (
        <button type="button" onClick={onRestore}>
          {TEXT.restoreVersion(version.version)}
        </button>
      )}
    </div>
  );
}

function Differences({
  agentId,
  from,
  to,
}: {
  agentId: string;
  from: number;
  to: number;
}) {
  const names = useNames();
  const diff = useQuery(diffQuery(agentId, from, to));
  if (!diff.data)
    return diff.error ? <ErrorMessage error={diff.error} /> : <Loading />;
  return (
    <>
      <p className="meta">
        Version {from} → version {to}
      </p>
      <Fields found={compareDefinitions(diff.data.changes, names)} />
    </>
  );
}

function RestoreVersion({
  agentId,
  version,
  onClose,
}: {
  agentId: string;
  version: number;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const names = useNames();
  // The comparison must start from the definition of now, not from a cache.
  const agent = useQuery({
    ...agentQuery(agentId),
    refetchOnMount: "always",
  });
  const now = agent.isFetchedAfterMount ? agent.data?.version : undefined;
  const [first, setFirst] = useState<number | null>(null);
  if (first === null && now !== undefined) setFirst(now);
  const diff = useQuery({
    ...diffQuery(agentId, now ?? 0, version),
    enabled: now !== undefined,
  });
  const save = useMutation({
    mutationFn: (base: number) => api.restoreAgent(agentId, version, base),
    onSuccess: (saved) => {
      client.setQueryData(keys.agent(agentId), saved);
      void client.invalidateQueries({ queryKey: keys.agents });
      onClose();
    },
    onError: (error) => {
      // Another save came first: read it, show it and ask again.
      if (error instanceof ApiError && error.code === "version_conflict")
        void client.invalidateQueries({ queryKey: keys.agent(agentId) });
    },
  });
  const conflict =
    save.error instanceof ApiError && save.error.code === "version_conflict";
  return (
    <RestoreDialog
      title={`${TEXT.restoreVersion(version)}?`}
      confirm={TEXT.restoreVersion(version)}
      found={
        now !== undefined && diff.data
          ? compareDefinitions(diff.data.changes, names)
          : null
      }
      aim={String(now)}
      moved={
        conflict || (first !== null && now !== first)
          ? TEXT.movedDefinition
          : null
      }
      error={(conflict ? null : save.error) ?? agent.error ?? diff.error}
      busy={save.isPending}
      onConfirm={() => {
        if (now !== undefined) save.mutate(now);
      }}
      onClose={onClose}
    />
  );
}
