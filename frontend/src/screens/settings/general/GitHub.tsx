import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useState } from "react";
import {
  finishReturn,
  githubApi,
  githubKey,
  githubQuery,
  openTop,
  pendingReturn,
  postManifest,
  returnAddress,
  type GitHubReturn,
} from "../../../api/github";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { Dialog, Loading, StatusChip } from "../../../components/ui";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { SettingCard } from "../parts";

/**
 * General > GitHub (TASK-66.11.1): the connection of the installation to
 * GitHub. The page shows the state, never a credential. A return of GitHub
 * (`takeReturn` at the start of the UI) opens this page, which posts the
 * code or the installation to the app.
 */
export function GitHub() {
  const state = useQuery(githubQuery());
  const [found] = useState(pendingReturn);
  return (
    <SettingCard title={SECTION.github.title} help={SECTION.github.intro}>
      {found ? <ReturnStep found={found} /> : null}
      {state.error ? <ErrorMessage error={state.error} /> : null}
      {state.data ? <Connection /> : state.error ? null : <Loading />}
    </SettingCard>
  );
}

/** The step after a return of GitHub: post the code or the installation. */
function ReturnStep({ found }: { found: GitHubReturn }) {
  const client = useQueryClient();
  const step = useMutation({
    mutationFn: async () => {
      if (found.kind === "created") {
        const result = await githubApi.created(found.code, found.state);
        client.setQueryData(githubKey, result.github);
        return result.install_url;
      }
      client.setQueryData(
        githubKey,
        await githubApi.installed(found.installationId, found.state),
      );
      return null;
    },
  });
  const { mutate } = step;
  useEffect(() => {
    // Once: a state works one time. The return leaves the store before
    // the post, so a second run of the effect (React StrictMode) posts
    // nothing.
    if (pendingReturn() !== found) return;
    finishReturn();
    mutate();
  }, [found, mutate]);
  if (step.isPending || step.isIdle) {
    return (
      <p role="status" aria-busy="true">
        Finishing the GitHub step…
      </p>
    );
  }
  if (step.error) {
    return (
      <div>
        <ErrorMessage error={step.error} />
        <p className="muted">Start the step again.</p>
      </div>
    );
  }
  const installUrl = step.data;
  return installUrl ? (
    <div role="status">
      <p>
        GitHub made the App. Now install it on the repositories of your agents.
      </p>
      <button
        type="button"
        className="primary"
        onClick={() => {
          openTop(installUrl);
        }}
      >
        Install on GitHub
      </button>
    </div>
  ) : (
    <p role="status">The App is installed.</p>
  );
}

/** The connection state and its actions. */
function Connection() {
  const client = useQueryClient();
  const { data } = useQuery(githubQuery());
  const [organization, setOrganization] = useState("");
  const [confirm, setConfirm] = useState(false);
  const orgId = useId();
  const connect = useMutation({
    mutationFn: () =>
      githubApi.connect(returnAddress(), organization.trim() || null),
    onSuccess: (result) => {
      postManifest(result);
    },
  });
  const install = useMutation({
    mutationFn: githubApi.install,
    onSuccess: (result) => {
      openTop(result.install_url);
    },
  });
  const disconnect = useMutation({
    mutationFn: githubApi.disconnect,
    onSuccess: (result) => {
      client.setQueryData(githubKey, result);
      setConfirm(false);
    },
  });
  if (!data) return null;
  if (!data.connected) {
    return (
      <form
        aria-label="Connect GitHub"
        onSubmit={(e) => {
          e.preventDefault();
          connect.mutate();
        }}
      >
        <p>
          <StatusChip tone="neutral">Not connected</StatusChip> No code agent
          pushes to GitHub.
        </p>
        <div className="field setting-field">
          <label htmlFor={orgId}>Organization (optional)</label>
          <input
            id={orgId}
            aria-describedby={`${orgId}-help`}
            value={organization}
            placeholder="Empty: your personal account"
            onChange={(e) => {
              setOrganization(e.target.value);
            }}
          />
          <p className="muted" id={`${orgId}-help`}>
            The GitHub organization that owns the App. Empty: your personal
            account owns it.
          </p>
        </div>
        <button
          type="submit"
          className="primary"
          disabled={connect.isPending}
          aria-busy={connect.isPending}
        >
          Connect GitHub
        </button>
        <p className="muted">
          GitHub opens. Confirm “Create GitHub App”, then install the App on the
          repositories of your agents.
        </p>
        <ErrorMessage error={connect.error} />
      </form>
    );
  }
  return (
    <div className="github-connection">
      <p>
        {data.installed ? (
          <StatusChip tone="success">Connected</StatusChip>
        ) : (
          <StatusChip tone="warning">Not installed</StatusChip>
        )}{" "}
        App <code>{data.slug}</code>
        {data.owner ? <> of {data.owner}</> : null}
      </p>
      {data.installed ? null : (
        <p>Install the App on the repositories of your agents.</p>
      )}
      <div className="setting-control">
        {data.installed ? (
          data.manage_url ? (
            <a href={data.manage_url} target="_blank" rel="noreferrer noopener">
              Manage on GitHub
            </a>
          ) : null
        ) : (
          <button
            type="button"
            className="primary"
            disabled={install.isPending}
            onClick={() => {
              install.mutate();
            }}
          >
            Install on GitHub
          </button>
        )}
        <button
          type="button"
          className="danger"
          onClick={() => {
            setConfirm(true);
          }}
        >
          Disconnect
        </button>
      </div>
      <ErrorMessage error={install.error ?? disconnect.error} />
      {confirm ? (
        <Dialog
          label="Disconnect GitHub"
          onClose={() => {
            setConfirm(false);
          }}
          actions={
            <>
              <button
                type="button"
                onClick={() => {
                  setConfirm(false);
                }}
              >
                Cancel
              </button>
              <button
                type="button"
                className="primary"
                disabled={disconnect.isPending}
                aria-busy={disconnect.isPending}
                onClick={() => {
                  disconnect.mutate();
                }}
              >
                Disconnect
              </button>
            </>
          }
        >
          <p>
            The app deletes the private key of the App and stops each push. The
            App stays on GitHub: delete it there in the settings of the App.
          </p>
        </Dialog>
      ) : null}
    </div>
  );
}
