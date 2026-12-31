/**
 * The /repos panel (TASK-241.7, design-machine section 21): the git
 * repositories that the machine registered, the last mirrored commit, the
 * push state and the GitHub remote of each, and how the commits get to the
 * app (TASK-299.1): the automatic copy or the git origin.
 *
 * The machine registers a repository; only the operator sets its remote and
 * its way. A save is one save of the definition
 * (`machine.repos.<name>`, `changeDefinition.ts`). The agent never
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
import type {
  AgentRemote,
  MachineRepoSettings,
  RepoWay,
} from "../../../api/types";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import {
  Dialog,
  EmptyState,
  Loading,
  StatusChip,
} from "../../../components/ui";
import { MACHINE_REPO_TEXT, REMOTE_FIELDS } from "../../../help";
import { changeDefinition } from "../changeDefinition";
import {
  machineReposKey,
  withRepo,
  type MachineRepo,
  type HistoryAnswer,
  type OriginCheck,
  type RepoOrigin,
} from "../machineRepos";
import type { PanelProps } from "./registry";

const EMPTY: AgentRemote = { url: "", push: true, allow_public: false };

const base = (agentId: string) =>
  `api/agents/${encodeURIComponent(agentId)}/machine/repos`;

const short = (commit: string | null) => (commit ? commit.slice(0, 12) : "—");

async function saveRepo(
  client: QueryClient,
  agentId: string,
  name: string,
  change: MachineRepoSettings,
) {
  await changeDefinition(client, agentId, (d) => withRepo(d, name, change));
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
  const { mirror, origin, push, remote } = repo;
  return (
    <li className="machine-repo" aria-label={repo.name}>
      <div className="machine-repo-head">
        <strong>{repo.name}</strong>{" "}
        {repo.path ? <code>{repo.path}</code> : null}
        <StatusChip tone="neutral">
          {origin ? MACHINE_REPO_TEXT.origin : MACHINE_REPO_TEXT.copy}
        </StatusChip>
        {!origin && mirror.diverged ? (
          <StatusChip tone="warning">History rewritten</StatusChip>
        ) : null}
        {!origin && mirror.error ? (
          <StatusChip tone="error">Copy failed</StatusChip>
        ) : null}
        {origin?.error ? (
          <StatusChip tone="error">Fetch failed</StatusChip>
        ) : null}
        {(origin ? origin.push_error : push.error) ? (
          <StatusChip tone="error">Push failed</StatusChip>
        ) : null}
        {push.visibility === "public" ? (
          <StatusChip tone="warning">Public repository</StatusChip>
        ) : null}
      </div>
      <p className="meta">
        {origin ? "main" : "Copied"}:{" "}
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
      {repo.template ? (
        <p className="meta">
          {MACHINE_REPO_TEXT.template}: {repo.template.version} ·{" "}
          {MACHINE_REPO_TEXT.templateState[repo.template.state]}
        </p>
      ) : null}
      {origin ? (
        <OriginState agentId={agentId} repo={repo} origin={origin} />
      ) : null}
      {!origin && mirror.diverged ? (
        <p role="alert">
          {MACHINE_REPO_TEXT.diverged} Machine:{" "}
          <code>{short(mirror.machine_commit)}</code>
        </p>
      ) : null}
      {!origin && mirror.error ? (
        <p className="error-box" role="alert">
          {mirror.error}
          {mirror.retry_at ? ` Next try: ${formatDate(mirror.retry_at)}.` : ""}
        </p>
      ) : null}
      {!origin && push.error ? (
        <p className="error-box" role="alert">
          {push.error}
          {push.retry_at ? ` Next try: ${formatDate(push.retry_at)}.` : ""}
        </p>
      ) : null}
      <WayControl agentId={agentId} repo={repo} />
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
          {origin ? "Fetch now" : "Copy now"}
        </button>
      </div>
      <ErrorMessage error={sync.error} />
    </li>
  );
}

/** The state of the app as the git origin. */
function OriginState({
  agentId,
  repo,
  origin,
}: {
  agentId: string;
  repo: MachineRepo;
  origin: RepoOrigin;
}) {
  // The dialog keeps the commits that it shows, also when the page loads new ones.
  const [asks, setAsks] = useState<HistoryAnswer | null>(null);
  const question =
    repo.remote && origin.other_history && origin.other_store
      ? {
          url: repo.remote.url,
          commit: origin.other_history,
          store: origin.other_store,
        }
      : null;
  return (
    <>
      <p className="meta">
        Address: <code>{origin.address}</code>
        {repo.remote && origin.fetched_at
          ? ` · Fetched: ${formatDate(origin.fetched_at)}`
          : ""}
        {` · Branches: ${String(origin.branches)}`}
        {origin.skipped > 0 ? ` · Not shown: ${String(origin.skipped)}` : ""}
      </p>
      {question ? (
        <div role="alert">
          <p>{MACHINE_REPO_TEXT.otherHistory}</p>
          <button
            type="button"
            onClick={() => {
              setAsks(question);
            }}
          >
            Compare and confirm
          </button>
        </div>
      ) : origin.error ? (
        <p className="error-box" role="alert">
          {origin.error}
          {origin.retry_at ? ` Next try: ${formatDate(origin.retry_at)}.` : ""}
        </p>
      ) : null}
      {origin.push_error ? (
        <p className="error-box" role="alert">
          {origin.push_error}
          {origin.push_error_at ? ` (${formatDate(origin.push_error_at)})` : ""}
        </p>
      ) : null}
      {origin.beside_main > 0 ? (
        <p role="alert">
          {MACHINE_REPO_TEXT.besideMain} {origin.beside_main}
        </p>
      ) : origin.no_main ? (
        <p role="alert">{MACHINE_REPO_TEXT.noMain}</p>
      ) : null}
      {origin.replaced ? (
        <p className="muted">
          {MACHINE_REPO_TEXT.replaced} <code>{origin.replaced}</code>
          {origin.replaced_at ? ` · ${formatDate(origin.replaced_at)}` : ""}
        </p>
      ) : null}
      {asks ? (
        <GitHubWins
          agentId={agentId}
          repo={repo}
          answer={asks}
          onClose={() => {
            setAsks(null);
          }}
        />
      ) : null}
    </>
  );
}

/** The choice between the automatic copy and the git origin. A change to the
 * origin first compares the histories. */
function WayControl({ agentId, repo }: { agentId: string; repo: MachineRepo }) {
  const client = useQueryClient();
  const id = useId();
  const [other, setOther] = useState<HistoryAnswer | null>(null);
  const change = useMutation({
    mutationFn: async (way: RepoWay) => {
      if (way === "origin" && repo.remote) {
        const found = await request<OriginCheck>(
          "POST",
          `${base(agentId)}/${encodeURIComponent(repo.name)}/origin/check`,
        );
        const { url, remote: commit, store } = found;
        if (found.history === "other" && url && commit && store) {
          setOther({ url, commit, store });
          return;
        }
      }
      await saveRepo(client, agentId, repo.name, { way });
    },
  });
  const choice = (way: RepoWay, label: string, help: string, off = false) => (
    <div>
      <label className="switch">
        <input
          type="radio"
          name={`${id}-way`}
          checked={repo.way === way}
          disabled={off || change.isPending}
          aria-describedby={`${id}-${way}`}
          onChange={() => {
            change.mutate(way);
          }}
        />
        <span>{label}</span>
      </label>
      <p className="muted" id={`${id}-${way}`}>
        {help}
      </p>
    </div>
  );
  const T = MACHINE_REPO_TEXT;
  return (
    <fieldset aria-busy={change.isPending}>
      <legend>{T.way}</legend>
      {choice("copy", T.copy, repo.path ? T.copyHelp : T.noPath, !repo.path)}
      {choice("origin", T.origin, T.originHelp)}
      <p className="muted" role="note">
        {T.whoCanPush}
      </p>
      <ErrorMessage error={change.error} />
      {other ? (
        <GitHubWins
          agentId={agentId}
          repo={repo}
          answer={other}
          onClose={() => {
            setOther(null);
          }}
        />
      ) : null}
    </fieldset>
  );
}

/** The operator confirms that the remote replaces main of the app. */
function GitHubWins({
  agentId,
  repo,
  answer,
  onClose,
}: {
  agentId: string;
  repo: MachineRepo;
  answer: HistoryAnswer;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const accept = useMutation({
    mutationFn: async () => {
      await request(
        "POST",
        `${base(agentId)}/${encodeURIComponent(repo.name)}/origin/accept`,
        answer,
      );
      if (repo.way === "origin")
        await client.invalidateQueries({ queryKey: machineReposKey(agentId) });
      else await saveRepo(client, agentId, repo.name, { way: "origin" });
    },
    onSuccess: onClose,
    // After a change of a commit, the next question shows the new one.
    onError: () =>
      client.invalidateQueries({ queryKey: machineReposKey(agentId) }),
  });
  return (
    <Dialog
      label={MACHINE_REPO_TEXT.otherTitle}
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="danger"
            disabled={accept.isPending}
            aria-busy={accept.isPending}
            onClick={() => {
              accept.mutate();
            }}
          >
            {MACHINE_REPO_TEXT.otherConfirm}
          </button>
        </>
      }
    >
      <p>{MACHINE_REPO_TEXT.otherQuestion}</p>
      <p className="meta">
        App: <code>{short(answer.store)}</code> · GitHub:{" "}
        <code>{short(answer.commit)}</code>
      </p>
      <ErrorMessage error={accept.error} />
    </Dialog>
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
      // The way stays: a new remote must not start a copy of an origin.
      saveRepo(client, agentId, repo.name, { remote, way: repo.way }),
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
