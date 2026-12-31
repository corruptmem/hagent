/**
 * The change of config files of a request (TASK-300, design-machine section 5.20).
 * The operator sees the difference of each file, then approves or denies all of
 * it. An approval names the digest of the content that the card shows. HA gets all
 * files of the change, or none.
 *
 * The write reloads nothing. After it, the card shows what is not active yet, with
 * a button for the reload actions and one for a restart of HA.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { createPortal } from "react-dom";
import {
  machineChatApi,
  machineChatKeys,
  type ChangedFile,
  type FileChange,
  type FileChangeRequest,
  type FileContent,
  type FileLine,
  type LineWarning,
} from "../../api/machineChat";
import { pinKeys } from "../../api/pins";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Dialog, Loading } from "../../components/ui";
import { Waiting } from "./AutomationChange";
import { SettledButton } from "./SettledButton";
import { useKept } from "./kept";

interface Props {
  agentId: string;
  request: FileChangeRequest;
}

function useContent({ agentId, request }: Props, enabled: boolean) {
  return useQuery({
    queryKey: machineChatKeys.files(agentId, request.id),
    queryFn: () => machineChatApi.fileContent(agentId, request.id),
    enabled,
  });
}

/** After each action, the chat and the pins load again. */
function useRefresh(agentId: string) {
  const client = useQueryClient();
  return async () => {
    await client.invalidateQueries({
      queryKey: machineChatKeys.agent(agentId),
    });
    await client.invalidateQueries({ queryKey: pinKeys.all });
  };
}

const LINE = { "+": "new", "-": "old", " ": "same", "@": "gap" } as const;

const ACTION: Record<ChangedFile["action"], string> = {
  add: "New file",
  edit: "Changed",
  delete: "Deleted",
};

/** The mark of a line. */
const FLAG: Record<LineWarning, string> = {
  secret: "looks like a secret",
  uses_secret: "uses a secret",
  runs: "runs or sends",
};

/** What the marks mean, above the files. */
const WARNING: Record<LineWarning, string> = {
  secret:
    "A line looks like a password, a key or a token. The file keeps it as plain text. A better place is secrets.yaml.",
  uses_secret:
    "A line uses a value of secrets.yaml. The agent cannot read it, but the change decides where Home Assistant sends or shows it.",
  runs: "A line can start a program on the Home Assistant machine, or send data to another machine.",
};

function Line({ line }: { line: FileLine }) {
  return (
    <span className={LINE[line.mark]}>
      {line.mark === "@" ? `… ${line.text}` : `${line.mark} ${line.text}`}
      {line.warnings.map((warning) => (
        <em key={warning} className="agent-card-flag">
          {FLAG[warning]}
        </em>
      ))}
      {"\n"}
    </span>
  );
}

function Content({
  content,
  files,
}: {
  content: FileContent;
  files: ChangedFile[];
}) {
  const found = new Set(
    content.files.flatMap((f) => f.diff.flatMap((line) => line.warnings)),
  );
  const warnings = (["secret", "runs", "uses_secret"] as const).filter((w) =>
    found.has(w),
  );
  return (
    <>
      {warnings.map((warning) => (
        <p key={warning} className="agent-card-warning">
          {WARNING[warning]}
        </p>
      ))}
      {content.files.map((file) => {
        const facts = files.find((f) => f.path === file.path);
        return (
          <section key={file.path} className="agent-card-file">
            <h4>
              <span>{file.name}</span>{" "}
              {facts ? <small>{ACTION[facts.action]}</small> : null}
            </h4>
            {facts?.ha_writes ? (
              <p>
                Home Assistant writes this file itself. A later save in its
                editor can remove the comments and change the layout.
              </p>
            ) : null}
            <pre
              className="diff agent-card-diff"
              role="region"
              aria-label={`Difference in ${file.name}`}
              // The keyboard must scroll a long difference.
              tabIndex={0}
            >
              {file.diff.map((line, index) => (
                <Line key={index} line={line} />
              ))}
            </pre>
          </section>
        );
      })}
    </>
  );
}

/** `input_boolean.reload` is `input_boolean`. */
const domainOf = (action: string) => action.split(".")[0] ?? action;

/** What the change needs after the write. */
function Needs({ change }: { change: FileChange }) {
  const { reload, restart, unused, unchecked } = change;
  return (
    <ul className="agent-card-names" aria-label="After the write">
      {reload.length ? (
        <li>Needs a reload: {reload.map(domainOf).join(", ")}</li>
      ) : null}
      {restart.length ? (
        <li>Needs a restart of Home Assistant: {restart.join(", ")}</li>
      ) : null}
      {reload.length || restart.length ? null : (
        <li>Needs no reload and no restart</li>
      )}
      {unused.length ? (
        <li>The configuration does not use: {unused.join(", ")}</li>
      ) : null}
      {unchecked.length ? (
        <li>
          {change.active === null
            ? `Not checked yet: ${unchecked.join(", ")}. Home Assistant does not run it now. After your approval, a full check runs before the write. It starts the code of this integration.`
            : `Home Assistant could not check: ${unchecked.join(", ")}. A package is not installed. Home Assistant installs it at the next start.`}
        </li>
      ) : null}
    </ul>
  );
}

/** Before the approval: a change that nobody can take back with Undo. */
function NoUndo({ change }: { change: FileChange }) {
  if (change.no_undo === null) return null;
  return (
    <div className="warning-box agent-card-problem">
      <p>This change has no Undo:</p>
      <p>{change.no_undo}</p>
    </div>
  );
}

/** Why the last approval or undo wrote nothing. HA can name some errors. */
function LastProblem({ change }: { change: FileChange }) {
  if (!change.problem || change.writing) return null;
  return (
    <div role="alert" className="warning-box agent-card-problem">
      <p>The last {change.problem.undo ? "undo" : "approval"} failed:</p>
      <p>{change.problem.message}</p>
    </div>
  );
}

/** The content of a decided change. The card loads it when a person opens it. */
export function FileDetails(props: Props) {
  const [open, setOpen] = useKept(`${props.request.id}:open`, false);
  const content = useContent(props, open);
  const { files } = props.request.change;
  return (
    <details
      className="agent-card-details"
      open={open}
      onToggle={(e) => {
        setOpen(e.currentTarget.open);
      }}
    >
      <summary>Show the change</summary>
      <div>
        {open && content.isPending ? <Loading inline /> : null}
        <ErrorMessage error={content.error} />
        {content.data ? <Content content={content.data} files={files} /> : null}
        {props.request.change.no_undo === null ? (
          <p>Undo works only while the files are as this change left them.</p>
        ) : (
          <NoUndo change={props.request.change} />
        )}
      </div>
    </details>
  );
}

/** After a write or an undo: what is not active yet, and how to make it so. */
export function Activation({ agentId, request }: Props) {
  const refresh = useRefresh(agentId);
  const [asking, setAsking] = useState(false);
  const { change } = request;
  const activate = useMutation({
    mutationFn: (action: "reload" | "restart") =>
      machineChatApi.activate(
        agentId,
        request.id,
        action === "reload" ? { action } : { action, confirm: true },
      ),
    onSettled: refresh,
  });
  if (change.active === null || change.writing) return null;
  if (change.active)
    return (
      <div className="agent-card-main">
        <p role="status">The files are active in Home Assistant.</p>
      </div>
    );
  const restarts = activate.isSuccess && activate.variables === "restart";
  return (
    <>
      <div className="agent-card-main">
        <p className="agent-card-warning" role="status">
          {restarts
            ? "Home Assistant restarts now. The card shows when the files are active."
            : "Not active yet. Home Assistant still uses the files from before."}
        </p>
        <Needs change={change} />
      </div>
      <ErrorMessage error={activate.error} />
      <div className="agent-card-actions" role="group" aria-label="Activation">
        {change.restart.length ? (
          <button
            type="button"
            disabled={activate.isPending || restarts}
            onClick={() => {
              setAsking(true);
            }}
          >
            Restart Home Assistant…
          </button>
        ) : null}
        {change.reload.length ? (
          <SettledButton
            className="agent-card-primary"
            disabled={activate.isPending || restarts}
            onPress={() => {
              activate.mutate("reload");
            }}
          >
            Reload {change.reload.map(domainOf).join(", ")}
          </SettledButton>
        ) : null}
      </div>
      {/* The message box covers a dialog inside the chat list. */}
      {asking
        ? createPortal(
            <Dialog
              label="Restart Home Assistant"
              onClose={() => {
                setAsking(false);
              }}
              actions={
                <>
                  <button
                    type="button"
                    onClick={() => {
                      setAsking(false);
                    }}
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    className="danger"
                    onClick={() => {
                      setAsking(false);
                      activate.mutate("restart");
                    }}
                  >
                    Restart
                  </button>
                </>
              }
            >
              <p>
                Home Assistant stops and starts again. Until then, no automation
                runs, and no app or panel can control the home.
              </p>
            </Dialog>,
            document.body,
          )
        : null}
    </>
  );
}

export function OpenFileChange({ agentId, request }: Props) {
  const refresh = useRefresh(agentId);
  const { change } = request;
  const { writing, digest } = change;
  const [note, setNote] = useKept(`${request.id}:change-note`, "");
  const content = useContent({ agentId, request }, true);
  // The operator approves only what the card shows.
  const shown = content.data?.digest === digest ? digest : null;
  const decide = useMutation({
    // The digest to approve, or null to deny.
    mutationFn: (approved: string | null) => {
      const text = note.trim() ? { note: note.trim() } : {};
      return approved
        ? machineChatApi.approveChange(agentId, request.id, {
            ...text,
            digest: approved,
          })
        : machineChatApi.deny(agentId, request.id, text);
    },
    onSettled: refresh,
  });
  return (
    <>
      <div className="agent-card-main">
        {content.isPending ? <Loading inline /> : null}
        <ErrorMessage error={content.error} />
        {content.data ? (
          <Content content={content.data} files={change.files} />
        ) : null}
        <Needs change={change} />
        <NoUndo change={change} />
        <p>
          Home Assistant checks the configuration before it writes. The write
          reloads nothing.
        </p>
        <LastProblem change={change} />
        {change.link_problem ? (
          <p role="alert">hagent cannot write now: {change.link_problem}.</p>
        ) : null}
        {change.right_off && !writing ? (
          <p>
            The agent has no right to propose this any more. Your approval still
            works.
          </p>
        ) : null}
        {writing ? null : (
          <input
            type="text"
            aria-label="Note to the agent"
            placeholder="Note to the agent"
            maxLength={2000}
            value={note}
            onChange={(e) => {
              setNote(e.target.value);
            }}
          />
        )}
      </div>
      {/* The card has the problem of a refused write (`LastProblem`). */}
      {change.problem ? null : <ErrorMessage error={decide.error} />}
      {writing ? (
        <Waiting agentId={agentId} request={request} />
      ) : (
        <div className="agent-card-actions" role="group" aria-label="Decision">
          <button
            type="button"
            disabled={decide.isPending}
            onClick={() => {
              decide.mutate(null);
            }}
          >
            Deny
          </button>
          <SettledButton
            className="agent-card-primary"
            disabled={
              decide.isPending || shown === null || change.link_problem !== null
            }
            onPress={() => {
              if (shown !== null) decide.mutate(shown);
            }}
          >
            {decide.isPending ? "Home Assistant checks…" : "Approve and write"}
          </SettledButton>
        </div>
      )}
    </>
  );
}

export { LastProblem as FileProblem };
