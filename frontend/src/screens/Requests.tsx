import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  requestKeys,
  requestListQuery,
  requestQuery,
  requestsApi,
  type ChangeRequest,
  type ChangeRequestWithPreview,
  type LockDiff,
  type RequestStatus,
} from "../api/requests";
import { Intro } from "../components/helpText";
import { Readable } from "../components/ShowRaw";
import {
  EmptyState,
  ErrorMessage,
  Loading,
  StatusChip,
  TableWrap,
} from "../components/ui";
import type { Tone } from "../components/ui";
import { REQUEST_TEXT } from "../help";
import { GuardedChanges } from "./GuardedChanges";
import { WaitingForYou } from "./WaitingForYou";
import { when } from "./inspect/format";

const TONES: Record<RequestStatus, Tone> = {
  pending: "info",
  applying: "info",
  approved: "success",
  rejected: "error",
  revoked: "neutral",
  invalid: "warning",
  superseded: "neutral",
  withdrawn: "neutral",
};

/** The class of one line of a unified diff (after the two file headers). */
function lineClass(line: string, index: number): string | undefined {
  if (index < 2) return undefined;
  if (line.startsWith("+")) return "new";
  if (line.startsWith("-")) return "old";
  return undefined;
}

function kindLabel(request: ChangeRequest): string {
  return REQUEST_TEXT[request.kind];
}

/**
 * The change requests of a code agent (TASK-66.9.1, design-code-first
 * 7.3): the list, and one request with its change, its text, the edit and
 * the decision.
 */
export function Requests({
  agentId,
  selected,
  onSelect,
}: {
  agentId: string;
  selected: string | null;
  onSelect: (requestId: string | null) => void;
}) {
  const list = useQuery(requestListQuery(agentId));
  return (
    <>
      <Intro id="requests" />
      <WaitingForYou agentId={agentId} />
      {list.error ? (
        <ErrorMessage error={list.error} />
      ) : !list.data ? (
        <Loading />
      ) : list.data.requests.length === 0 ? (
        <EmptyState>{REQUEST_TEXT.none}</EmptyState>
      ) : (
        <>
          <p className="muted">
            {REQUEST_TEXT.pending(String(list.data.pending))}
          </p>
          <TableWrap>
            <table className="data" aria-label={REQUEST_TEXT.list}>
              <thead>
                <tr>
                  <th>Status</th>
                  <th>File</th>
                  <th>Reason</th>
                  <th>Created</th>
                </tr>
              </thead>
              <tbody>
                {list.data.requests.map((r) => (
                  <tr
                    key={r.id}
                    aria-selected={r.id === selected}
                    className={r.id === selected ? "selected" : undefined}
                  >
                    <td>
                      <StatusChip tone={TONES[r.status]}>{r.status}</StatusChip>
                    </td>
                    <td>
                      <button
                        type="button"
                        className="link"
                        onClick={() => {
                          onSelect(r.id);
                        }}
                      >
                        {r.path}
                      </button>
                    </td>
                    <td>{r.reason || r.error}</td>
                    <td>{when(r.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableWrap>
        </>
      )}
      {selected ? (
        <RequestDetail key={selected} agentId={agentId} requestId={selected} />
      ) : list.data && list.data.requests.length > 0 ? (
        <p className="muted">{REQUEST_TEXT.select}</p>
      ) : null}
      <GuardedChanges agentId={agentId} />
    </>
  );
}

function RequestDetail({
  agentId,
  requestId,
}: {
  agentId: string;
  requestId: string;
}) {
  const query = useQuery(requestQuery(agentId, requestId));
  if (query.error) return <ErrorMessage error={query.error} />;
  if (!query.data) return <Loading />;
  const request = query.data;
  return (
    <section
      className="card request-detail"
      aria-label={`Request ${request.path}`}
    >
      <h3>
        {kindLabel(request)}{" "}
        <StatusChip tone={TONES[request.status]}>{request.status}</StatusChip>
      </h3>
      <p className="muted">
        {when(request.created_at)} · commit{" "}
        <code>{request.commit.slice(0, 12)}</code>
      </p>
      {request.reason ? (
        <>
          <h4>{REQUEST_TEXT.reason}</h4>
          <p>{request.reason}</p>
        </>
      ) : null}
      {request.error ? (
        <>
          <h4>{REQUEST_TEXT.problems}</h4>
          <p role="alert">{request.error}</p>
        </>
      ) : null}
      {request.status === "pending" ? <Preview request={request} /> : null}
      {request.status === "applying" ? (
        <p role="status">{REQUEST_TEXT.applying}</p>
      ) : null}
      <LockChange request={request} />
      {request.status === "pending" ? (
        <Decide agentId={agentId} request={request} />
      ) : request.status === "applying" ? null : (
        <Decided agentId={agentId} request={request} />
      )}
    </section>
  );
}

function Preview({ request }: { request: ChangeRequestWithPreview }) {
  const preview = request.preview;
  if (!preview) return null;
  return (
    <>
      <h4>{REQUEST_TEXT.change}</h4>
      {preview.error ? (
        <p role="alert">
          {REQUEST_TEXT.noApply} {preview.error}
        </p>
      ) : null}
      {preview.changes ? (
        <TableWrap>
          <table className="data diff" aria-label={REQUEST_TEXT.change}>
            <thead>
              <tr>
                <th>Field</th>
                <th>Current</th>
                <th>New</th>
              </tr>
            </thead>
            <tbody>
              {preview.changes.map((change) => (
                <tr key={change.path}>
                  <td>
                    <code>{change.path}</code>
                  </td>
                  <td>
                    <div className="old">
                      <Readable value={change.old} />
                    </div>
                  </td>
                  <td>
                    <div className="new">
                      <Readable value={change.new} />
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      ) : null}
      {preview.diff ? (
        <pre className="content" aria-label="Diff of OPERATOR.md">
          {preview.diff.map((line, i) => (
            <span key={i} className={lineClass(line, i)}>
              {line}
              {"\n"}
            </span>
          ))}
        </pre>
      ) : null}
      {preview.packages ? (
        <TableWrap>
          <table className="data" aria-label={REQUEST_TEXT.packages}>
            <thead>
              <tr>
                <th>Package</th>
                <th>Version</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {preview.packages.map((p) => (
                <tr key={p.name}>
                  <td>
                    <code>{p.name}</code>
                  </td>
                  <td>
                    <code>{p.specifier || "any"}</code>
                  </td>
                  <td>{p.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      ) : null}
    </>
  );
}

function Decide({
  agentId,
  request,
}: {
  agentId: string;
  request: ChangeRequestWithPreview;
}) {
  const client = useQueryClient();
  const current = request.edited ?? request.text;
  const [text, setText] = useState(current);
  const [note, setNote] = useState("");
  const refresh = async () => {
    await client.invalidateQueries({ queryKey: requestKeys.all(agentId) });
  };
  const edit = useMutation({
    mutationFn: () => requestsApi.edit(agentId, request.id, text),
    onSuccess: refresh,
  });
  const approve = useMutation({
    mutationFn: () =>
      requestsApi.approve(
        agentId,
        request.id,
        request.preview?.version ?? null,
        note,
      ),
    onSuccess: refresh,
  });
  const reject = useMutation({
    mutationFn: () => requestsApi.reject(agentId, request.id, note),
    onSuccess: refresh,
  });
  const busy = edit.isPending || approve.isPending || reject.isPending;
  const changed = text !== current;
  const packages = request.kind === "packages";
  return (
    <>
      {request.edited !== null ? (
        <p className="muted">{REQUEST_TEXT.edited}</p>
      ) : null}
      <div className="field">
        <label htmlFor="request-text">{REQUEST_TEXT.text}</label>
        <textarea
          id="request-text"
          rows={Math.min(24, Math.max(6, text.split("\n").length + 1))}
          spellCheck={false}
          value={text}
          aria-describedby="request-text-help"
          onChange={(e) => {
            setText(e.target.value);
          }}
        />
        <small className="help" id="request-text-help">
          {REQUEST_TEXT.textHelp}
        </small>
      </div>
      <div className="actions">
        <button
          type="button"
          disabled={!changed || busy}
          onClick={() => {
            edit.mutate();
          }}
        >
          {REQUEST_TEXT.saveEdit}
        </button>
      </div>
      <ErrorMessage error={edit.error} />
      <div className="field">
        <label htmlFor="request-note">{REQUEST_TEXT.note}</label>
        <textarea
          id="request-note"
          rows={3}
          value={note}
          aria-describedby="request-note-help"
          onChange={(e) => {
            setNote(e.target.value);
          }}
        />
        <small className="help" id="request-note-help">
          {REQUEST_TEXT.noteHelp}
        </small>
      </div>
      {packages ? <p className="muted">{REQUEST_TEXT.packagesNote}</p> : null}
      <div className="actions">
        {packages ? null : (
          <button
            type="button"
            className="primary"
            disabled={busy || changed || !!request.preview?.error}
            onClick={() => {
              approve.mutate();
            }}
          >
            {REQUEST_TEXT.approve}
          </button>
        )}
        <button
          type="button"
          className="danger"
          disabled={busy}
          onClick={() => {
            reject.mutate();
          }}
        >
          {REQUEST_TEXT.reject}
        </button>
      </div>
      <ErrorMessage error={approve.error ?? reject.error} />
    </>
  );
}

function isLockDiff(value: unknown): value is LockDiff {
  if (typeof value !== "object" || value === null) return false;
  const v = value as Record<string, unknown>;
  return (
    Array.isArray(v.added) &&
    Array.isArray(v.removed) &&
    Array.isArray(v.changed)
  );
}

/** The change of uv.lock of a package request (TASK-66.9.2). */
function LockChange({ request }: { request: ChangeRequest }) {
  const diff = request.detail.lock_diff;
  if (!isLockDiff(diff)) return null;
  const rows = [
    ...diff.added.map((p) => ({ name: p.name, old: "", new: p.version })),
    ...diff.removed.map((p) => ({ name: p.name, old: p.version, new: "" })),
    ...diff.changed,
  ].sort((a, b) => a.name.localeCompare(b.name));
  return (
    <>
      <h4>{REQUEST_TEXT.lockChange}</h4>
      {rows.length === 0 ? (
        <p className="muted">{REQUEST_TEXT.noLockChange}</p>
      ) : (
        <TableWrap>
          <table className="data diff" aria-label={REQUEST_TEXT.lockChange}>
            <thead>
              <tr>
                <th>Package</th>
                <th>Current</th>
                <th>New</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.name}>
                  <td>
                    <code>{row.name}</code>
                  </td>
                  <td className="old">{row.old || "(none)"}</td>
                  <td className="new">{row.new || "(removed)"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </>
  );
}

function Revoke({
  agentId,
  request,
}: {
  agentId: string;
  request: ChangeRequest;
}) {
  const client = useQueryClient();
  const [note, setNote] = useState("");
  const revoke = useMutation({
    mutationFn: () => requestsApi.revoke(agentId, request.id, note),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: requestKeys.all(agentId) });
    },
  });
  return (
    <>
      <p className="muted">{REQUEST_TEXT.revokeNote}</p>
      <div className="field">
        <label htmlFor="revoke-note">{REQUEST_TEXT.note}</label>
        <textarea
          id="revoke-note"
          rows={2}
          value={note}
          aria-describedby="revoke-note-help"
          onChange={(e) => {
            setNote(e.target.value);
          }}
        />
        <small className="help" id="revoke-note-help">
          {REQUEST_TEXT.noteHelp}
        </small>
      </div>
      <div className="actions">
        <button
          type="button"
          className="danger"
          disabled={revoke.isPending}
          onClick={() => {
            revoke.mutate();
          }}
        >
          {REQUEST_TEXT.revoke}
        </button>
      </div>
      <ErrorMessage error={revoke.error} />
    </>
  );
}

function Decided({
  agentId,
  request,
}: {
  agentId: string;
  request: ChangeRequest;
}) {
  const revocable =
    request.kind === "packages" &&
    request.status === "approved" &&
    typeof request.detail.previous === "object" &&
    request.detail.previous !== null;
  return (
    <>
      <p>{REQUEST_TEXT.decided(request.status)}</p>
      {revocable ? <Revoke agentId={agentId} request={request} /> : null}
      {request.result_version !== null ? (
        <p>{REQUEST_TEXT.version(String(request.result_version))}</p>
      ) : null}
      {request.note ? (
        <>
          <h4>{REQUEST_TEXT.note}</h4>
          <p>{request.note}</p>
        </>
      ) : null}
      <h4>{REQUEST_TEXT.text}</h4>
      <pre className="content">{request.edited ?? request.text}</pre>
    </>
  );
}
