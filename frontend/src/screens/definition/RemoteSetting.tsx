import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useId, useState } from "react";
import { ApiError, api } from "../../api/client";
import { githubQuery } from "../../api/github";
import { keys } from "../../api/queries";
import type { Agent, AgentDefinition, AgentRemote } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { NOTES, REMOTE_FIELDS } from "../../help";

const EMPTY: AgentRemote = { url: "", push: true, allow_public: false };

/**
 * The GitHub remote of a code agent (TASK-66.11.1, the definition field
 * `remote`). Only the operator sets it: the app rejects each change of
 * `[core.remote]` by the agent. A save sends the current definition with
 * only `remote` changed. A version conflict keeps the draft and loads the
 * current definition.
 */
export function RemoteSetting({
  agent,
  onReload,
}: {
  agent: Agent;
  onReload: () => Promise<void>;
}) {
  const client = useQueryClient();
  const github = useQuery(githubQuery());
  const current = agent.definition.remote ?? null;
  const [draft, setDraft] = useState<AgentRemote | null>(null);
  const id = useId();
  const save = useMutation({
    mutationFn: (remote: AgentRemote | null) => {
      const definition: AgentDefinition = { ...agent.definition };
      if (remote) definition.remote = { ...remote, url: remote.url.trim() };
      else delete definition.remote;
      return api.updateAgent(agent.id, definition, agent.version);
    },
    onSuccess: async (result) => {
      client.setQueryData(keys.agent(agent.id), result);
      setDraft(null);
      await client.invalidateQueries({ queryKey: keys.agents });
    },
    onError: async (err) => {
      if (err instanceof ApiError && err.code === "version_conflict")
        await onReload();
    },
  });
  const conflict =
    save.error instanceof ApiError && save.error.code === "version_conflict";
  const notReady =
    github.data && !(github.data.connected && github.data.installed);
  return (
    <section className="remote-setting" data-path="remote">
      <h3>{REMOTE_FIELDS.url.label}</h3>
      {draft ? (
        <form
          aria-label="Remote"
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
                setDraft({ ...draft, url: e.target.value });
              }}
            />
            <p className="muted" id={`${id}-url-help`}>
              {REMOTE_FIELDS.url.help}
            </p>
          </div>
          <label className="switch">
            <input
              type="checkbox"
              aria-describedby={`${id}-push-help`}
              checked={draft.push}
              onChange={() => {
                setDraft({ ...draft, push: !draft.push });
              }}
            />
            <span>{REMOTE_FIELDS.push.label}</span>
          </label>
          <p className="muted" id={`${id}-push-help`}>
            {REMOTE_FIELDS.push.help}
          </p>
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
            {REMOTE_FIELDS.allowPublic.help}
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
            {current ? "Change" : "Set remote"}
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
              Remove
            </button>
          ) : null}
        </div>
      )}
      {(current ?? draft) && notReady ? (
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
      {conflict ? (
        <p className="error-box" role="alert">
          {NOTES.remoteConflict}
        </p>
      ) : (
        <ErrorMessage error={save.error} />
      )}
    </section>
  );
}
