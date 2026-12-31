/**
 * The /repos panel (TASK-241.7, design-machine section 21): the git
 * repositories that the machine registered, the last mirrored commit, the
 * push state and the GitHub remote of each.
 *
 * The machine registers a repository; only the operator sets its remote.
 * A save of the remote is one save of the definition
 * (`machine.repos.<name>.remote`, `changeDefinition.ts`). The agent never
 * takes part: the channel has no route that writes the definition.
 */
import { Link } from "@tanstack/react-router";
import {
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";
import { useId, useState } from "react";
import { request } from "../../../api/client";
import { githubQuery } from "../../../api/github";
import type { AgentRemote } from "../../../api/types";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { EmptyState, Loading, StatusChip } from "../../../components/ui";
import { MACHINE_REPO_TEXT, REMOTE_FIELDS } from "../../../help";
import { changeDefinition } from "../changeDefinition";
import { machineReposKey, withRemote, type MachineRepo } from "../machineRepos";
import type { PanelProps } from "./registry";

const EMPTY: AgentRemote = { url: "", push: true, allow_public: false };

const base = (agentId: string) =>
  `api/agents/${encodeURIComponent(agentId)}/machine/repos`;

const short = (commit: string | null) => (commit ? commit.slice(0, 12) : "—");

async function saveRemote(
  client: QueryClient,
  agentId: string,
  name: string,
  remote: AgentRemote | null,
) {
  await changeDefinition(client, agentId, (d) => withRemote(d, name, remote));
  await client.invalidateQueries({ queryKey: machineReposKey(agentId) });
}

export default function ReposPanel({ agentId }: PanelProps) {
  const repos = useQuery({
    queryKey: machineReposKey(agentId),
    queryFn: () => request<{ repos: MachineRepo[] }>("GET", base(agentId)),
  });
  if (repos.error) return <ErrorMessage error={repos.error} />;
  if (repos.isPending) return <Loading />;
  return (
    <div className="machine-screen">
      <section className="panel machine-repos">
        <h3>Repositories</h3>
        <p className="muted">{MACHINE_REPO_TEXT.intro}</p>
        {repos.data.repos.length === 0 ? (
          <EmptyState>{MACHINE_REPO_TEXT.empty}</EmptyState>
        ) : (
          <ul className="machine-repo-list" aria-label="Repositories">
            {repos.data.repos.map((repo) => (
              <RepoRow key={repo.name} agentId={agentId} repo={repo} />
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function RepoRow({ agentId, repo }: { agentId: string; repo: MachineRepo }) {
  const client = useQueryClient();
  const sync = useMutation({
    mutationFn: () =>
      request<{ queued: boolean }>(
        "POST",
        `${base(agentId)}/${encodeURIComponent(repo.name)}/sync`,
      ),
    onSuccess: () =>
      client.invalidateQueries({ queryKey: machineReposKey(agentId) }),
  });
  const { mirror, push, remote } = repo;
  return (
    <li className="machine-repo" aria-label={repo.name}>
      <div className="machine-repo-head">
        <strong>{repo.name}</strong> <code>{repo.path}</code>
        {mirror.diverged ? (
          <StatusChip tone="warning">History rewritten</StatusChip>
        ) : null}
        {mirror.error ? (
          <StatusChip tone="error">Copy failed</StatusChip>
        ) : null}
        {push.error ? <StatusChip tone="error">Push failed</StatusChip> : null}
        {push.visibility === "public" ? (
          <StatusChip tone="warning">Public repository</StatusChip>
        ) : null}
      </div>
      <p className="meta">
        Copied:{" "}
        <code title={mirror.commit ?? undefined}>{short(mirror.commit)}</code>
        {mirror.mirrored_at ? ` · ${formatDate(mirror.mirrored_at)}` : ""}
        {remote ? (
          <>
            {" "}
            · Pushed:{" "}
            <code title={push.pushed ?? undefined}>{short(push.pushed)}</code>
            {push.pushed_at ? ` · ${formatDate(push.pushed_at)}` : ""}
          </>
        ) : null}
      </p>
      {mirror.diverged ? (
        <p role="alert">
          {MACHINE_REPO_TEXT.diverged} Machine:{" "}
          <code>{short(mirror.machine_commit)}</code>
        </p>
      ) : null}
      {mirror.error ? (
        <p className="error-box" role="alert">
          {mirror.error}
          {mirror.retry_at ? ` Next try: ${formatDate(mirror.retry_at)}.` : ""}
        </p>
      ) : null}
      {push.error ? (
        <p className="error-box" role="alert">
          {push.error}
          {push.retry_at ? ` Next try: ${formatDate(push.retry_at)}.` : ""}
        </p>
      ) : null}
      <RemoteControl agentId={agentId} repo={repo} />
      <div className="toolbar">
        <button
          type="button"
          disabled={sync.isPending}
          aria-busy={sync.isPending}
          onClick={() => {
            sync.mutate();
          }}
        >
          Copy now
        </button>
      </div>
      <ErrorMessage error={sync.error} />
    </li>
  );
}

function RemoteControl({
  agentId,
  repo,
}: {
  agentId: string;
  repo: MachineRepo;
}) {
  const client = useQueryClient();
  const github = useQuery(githubQuery());
  const [draft, setDraft] = useState<AgentRemote | null>(null);
  const id = useId();
  const current = repo.remote;
  const save = useMutation({
    mutationFn: (remote: AgentRemote | null) =>
      saveRemote(client, agentId, repo.name, remote),
    onSuccess: () => {
      setDraft(null);
    },
  });
  const notReady =
    github.data && !(github.data.connected && github.data.installed);
  return (
    <div className="machine-repo-remote">
      {draft ? (
        <form
          aria-label={`Remote of ${repo.name}`}
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate(draft);
          }}
        >
          <div className="field">
            <label htmlFor={`${id}-url`}>{REMOTE_FIELDS.url.label}</label>
            <input
              id={`${id}-url`}
              type="url"
              required
              aria-describedby={`${id}-url-help`}
              placeholder="https://github.com/owner/repository"
              value={draft.url}
              onChange={(e) => {
                const url = e.target.value;
                // The second confirmation is for one repository: a new
                // address needs it again.
                const other =
                  current?.allow_public && url.trim() !== current.url;
                setDraft({
                  ...draft,
                  url,
                  allow_public: other ? false : draft.allow_public,
                });
              }}
            />
            <p className="muted" id={`${id}-url-help`}>
              {MACHINE_REPO_TEXT.remoteHelp}
            </p>
          </div>
          <label className="switch">
            <input
              type="checkbox"
              checked={draft.push}
              onChange={() => {
                setDraft({ ...draft, push: !draft.push });
              }}
            />
            <span>{REMOTE_FIELDS.push.label}</span>
          </label>
          <label className="switch">
            <input
              type="checkbox"
              aria-describedby={`${id}-public-help`}
              checked={draft.allow_public}
              onChange={() => {
                setDraft({ ...draft, allow_public: !draft.allow_public });
              }}
            />
            <span>{REMOTE_FIELDS.allowPublic.label}</span>
          </label>
          <p className="muted" id={`${id}-public-help`}>
            {MACHINE_REPO_TEXT.allowPublicHelp}
          </p>
          <div className="toolbar">
            <button
              type="submit"
              className="primary"
              disabled={save.isPending || !draft.url.trim()}
              aria-busy={save.isPending}
            >
              Save
            </button>
            <button
              type="button"
              onClick={() => {
                save.reset();
                setDraft(null);
              }}
            >
              Cancel
            </button>
          </div>
        </form>
      ) : (
        <div className="toolbar">
          {current ? (
            <span>
              <code>{current.url}</code>{" "}
              <span className="muted">
                {current.push ? "Push on" : "Push off"}
                {current.allow_public ? " · public allowed" : ""}
              </span>
            </span>
          ) : (
            <span className="muted">No remote: the app does not push.</span>
          )}
          <button
            type="button"
            onClick={() => {
              setDraft(current ?? EMPTY);
            }}
          >
            {current ? "Change remote" : "Set remote"}
          </button>
          {current ? (
            <button
              type="button"
              className="danger"
              disabled={save.isPending}
              onClick={() => {
                save.mutate(null);
              }}
            >
              Remove remote
            </button>
          ) : null}
        </div>
      )}
      {current && notReady ? (
        <p className="muted" role="note">
          GitHub is not connected or the App is not installed, so the app does
          not push. Open{" "}
          <Link
            to="/settings/$scope/$page"
            params={{ scope: "general", page: "github" }}
          >
            Settings › GitHub
          </Link>
          .
        </p>
      ) : null}
      <ErrorMessage error={save.error} />
    </div>
  );
}
