/**
 * The versions of the machine of a machine agent (TASK-210.7,
 * design-machine section 11): the disk use of the versions, the operator
 * revert, the save by the operator and the broken version at /mnt/broken.
 *
 * A version is a snapshot of the root file system of the machine. The
 * agent saves versions itself; the app saves one each day, one before
 * each definition change and one before each revert (the broken
 * version). Only the operator reverts or removes a version.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { request } from "../../api/client";
import { appUrl } from "../../base";
import { formatDate } from "../../components/dateTime";
import { ErrorMessage } from "../../components/ErrorMessage";
import { formatBytes } from "../../components/format";
import {
  Dialog,
  EmptyState,
  Icon,
  Loading,
  StatusChip,
} from "../../components/ui";

export interface MachineVersion {
  id: string;
  time: string;
  label: string;
  reason:
    "agent" | "schedule" | "definition_change" | "before_revert" | "operator";
  bytes: number;
  broken: boolean;
  mounted: boolean;
  revert_error: "old_layout" | null;
}

export interface MachineVersions {
  versions: MachineVersion[];
  disk_used_bytes: number;
  disk_cap_bytes: number;
  /** The disk use that the cap cannot remove (TASK-237). */
  disk_kept_bytes: number;
  /** The kept versions fill the cap: no new version fits. */
  cap_full: boolean;
  broken_mounted: string | null;
}

interface RevertResult {
  version: string;
  broken_version: string;
  broken_mounted: boolean;
  started: boolean;
}

const REASON: Record<MachineVersion["reason"], string> = {
  agent: "Agent",
  schedule: "Daily",
  definition_change: "Definition change",
  before_revert: "Before revert",
  operator: "Operator",
};

/** The longest label that the app takes. */
const MAX_LABEL = 200;

const base = (agentId: string) =>
  `api/agents/${encodeURIComponent(agentId)}/machine`;

const machineVersionsKey = (agentId: string) => ["machine-versions", agentId];

export function MachineVersionsView({ agentId }: { agentId: string }) {
  const client = useQueryClient();
  const key = machineVersionsKey(agentId);
  const versions = useQuery({
    queryKey: key,
    queryFn: () => request<MachineVersions>("GET", `${base(agentId)}/versions`),
  });
  const [reverting, setReverting] = useState<MachineVersion | null>(null);
  const [deleting, setDeleting] = useState<MachineVersion | null>(null);
  const [mount, setMount] = useState(true);
  const [label, setLabel] = useState("");
  const [done, setDone] = useState<(RevertResult & { asked: boolean }) | null>(
    null,
  );
  const refresh = () => client.invalidateQueries({ queryKey: key });

  const save = useMutation({
    mutationFn: (text: string) =>
      request<MachineVersion>("POST", `${base(agentId)}/versions`, {
        label: text,
      }),
    onSuccess: () => {
      setLabel("");
      void refresh();
    },
  });
  const revert = useMutation({
    mutationFn: ({ v, asked }: { v: MachineVersion; asked: boolean }) =>
      request<RevertResult>(
        "POST",
        `${base(agentId)}/versions/${encodeURIComponent(v.id)}/revert`,
        { mount_broken: asked },
      ),
    onSuccess: (result, { asked }) => {
      setReverting(null);
      setDone({ ...result, asked });
      void refresh();
    },
  });
  const remove = useMutation({
    mutationFn: (v: MachineVersion) =>
      request<null>(
        "DELETE",
        `${base(agentId)}/versions/${encodeURIComponent(v.id)}`,
      ),
    onSuccess: () => {
      setDeleting(null);
      void refresh();
    },
  });
  const unmount = useMutation({
    mutationFn: () => request<null>("DELETE", `${base(agentId)}/broken`),
    onSuccess: () => void refresh(),
  });

  if (versions.error) return <ErrorMessage error={versions.error} />;
  if (versions.isPending) return <Loading />;
  const data = versions.data;
  const share = data.disk_cap_bytes
    ? Math.min(100, (100 * data.disk_used_bytes) / data.disk_cap_bytes)
    : 0;

  return (
    <section className="machine-versions">
      <div className="panel">
        <h3>Versions</h3>
        <p>
          Disk use: {formatBytes(data.disk_used_bytes)} of{" "}
          {formatBytes(data.disk_cap_bytes)} ({share.toFixed(0)}%)
        </p>
        {data.cap_full ? (
          <p role="alert">
            <StatusChip tone="warning">Cap full</StatusChip> No new version
            fits: {formatBytes(data.disk_kept_bytes)} are versions that the cap
            keeps. Delete definition-change, operator or broken versions to make
            room.
          </p>
        ) : null}
        {data.broken_mounted ? (
          <p>
            <StatusChip tone="warning">/mnt/broken</StatusChip>{" "}
            <code>{data.broken_mounted}</code>{" "}
            <button
              type="button"
              disabled={unmount.isPending}
              onClick={() => {
                unmount.mutate();
              }}
            >
              Remove /mnt/broken
            </button>
          </p>
        ) : null}
        <ErrorMessage error={unmount.error} />
        {done ? (
          <p role="status">
            Reverted to <code>{done.version}</code>. The state before the revert
            is version <code>{done.broken_version}</code>
            {done.broken_mounted ? ", read-only at /mnt/broken" : ""}.
            {done.asked && !done.broken_mounted
              ? " The app could not show it at /mnt/broken."
              : ""}
            {done.started ? "" : " The agent is off: the machine stays off."}
          </p>
        ) : null}

        <form
          className="machine-version-save"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate(label.trim());
          }}
        >
          <label>
            Label (optional)
            <input
              value={label}
              maxLength={MAX_LABEL}
              disabled={save.isPending}
              onChange={(e) => {
                setLabel(e.target.value);
              }}
            />
          </label>
          <button type="submit" disabled={save.isPending}>
            Save a version
          </button>
        </form>
        <ErrorMessage error={save.error} />

        {data.versions.length === 0 ? (
          <EmptyState>No versions yet.</EmptyState>
        ) : (
          <ul className="machine-version-list" aria-label="Machine versions">
            {data.versions.map((v) => (
              <li key={v.id} className="machine-version">
                <div className="machine-version-main">
                  <span className="machine-version-head">
                    <strong title={v.id}>{formatDate(v.time)}</strong>
                    <StatusChip tone="neutral">{REASON[v.reason]}</StatusChip>
                    {v.mounted ? (
                      <StatusChip tone="warning">/mnt/broken</StatusChip>
                    ) : null}
                  </span>
                  <span className="meta">
                    {v.label ? `${v.label} · ` : ""}
                    {formatBytes(v.bytes)} own data
                  </span>
                  {v.revert_error ? (
                    <span className="meta">
                      Old machine layout. hagent cannot start this version.
                    </span>
                  ) : null}
                </div>
                <span className="actions">
                  {v.revert_error ? null : (
                    <button
                      type="button"
                      onClick={() => {
                        revert.reset();
                        setMount(true);
                        setReverting(v);
                      }}
                    >
                      Revert
                    </button>
                  )}
                  <a
                    className="button"
                    href={appUrl(
                      `${base(agentId)}/versions/${encodeURIComponent(v.id)}/export`,
                    ).toString()}
                    download
                  >
                    Export
                  </a>
                  <button
                    type="button"
                    className="ghost icon-only"
                    aria-label="Delete"
                    title="Delete"
                    onClick={() => {
                      remove.reset();
                      setDeleting(v);
                    }}
                  >
                    <Icon name="trash" size={16} />
                  </button>
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>

      {reverting ? (
        <Dialog
          label="Revert the machine"
          onClose={() => {
            setReverting(null);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setReverting(null);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className="primary"
                disabled={revert.isPending}
                onClick={() => {
                  revert.mutate({ v: reverting, asked: mount });
                }}
              >
                Revert
              </button>
            </>
          }
        >
          <p>
            The machine goes back to the version of {formatDate(reverting.time)}
            . The app saves the current state as a version first. When the agent
            is on, the machine then starts again.
          </p>
          <label>
            <input
              type="checkbox"
              checked={mount}
              onChange={(e) => {
                setMount(e.target.checked);
              }}
            />{" "}
            Show the current state read-only at /mnt/broken
          </label>
          <ErrorMessage error={revert.error} />
        </Dialog>
      ) : null}

      {deleting ? (
        <Dialog
          label="Delete the version"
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
                Delete
              </button>
            </>
          }
        >
          <p>
            Delete the version of {formatDate(deleting.time)}? It cannot come
            back.
          </p>
          <ErrorMessage error={remove.error} />
        </Dialog>
      ) : null}
    </section>
  );
}
