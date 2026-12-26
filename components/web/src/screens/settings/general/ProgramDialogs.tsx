import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import {
  PERMISSIONS,
  programsApi,
  programsKey,
  type ConnectedProgram,
  type ProgramRights,
} from "../../../api/programs";
import { agentsQuery } from "../../../api/queries";
import { CopyText } from "../../../components/CopyText";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { Dialog, Loading } from "../../../components/ui";
import { PROGRAMS } from "../../../help";

const MAX_NAME = 100;
const FIRST_DAYS = 90;

/** The list with one item more or less. */
const toggled = <T,>(list: readonly T[], item: T, on: boolean): T[] =>
  on ? [...list, item] : list.filter((i) => i !== item);

/** The rights that the app takes: an agent can be gone since the access started,
 * and the app refuses an ID that it does not know. */
function useRights(first: ProgramRights) {
  const agents = useQuery(agentsQuery());
  const [rights, setRights] = useState(first);
  const known = new Set(agents.data?.map((a) => a.id));
  const valid = {
    agents: rights.agents.filter((id) => known.has(id)),
    permissions: rights.permissions,
  };
  const complete = valid.agents.length > 0 && valid.permissions.length > 0;
  return { agents, rights: valid, setRights, complete };
}

/** The agents and the permissions as two lists of check boxes. */
function RightsFields({
  agents,
  rights,
  setRights,
}: Pick<ReturnType<typeof useRights>, "agents" | "rights" | "setRights">) {
  const sorted = [...(agents.data ?? [])].sort((a, b) =>
    a.name.localeCompare(b.name),
  );
  return (
    <>
      <ErrorMessage error={agents.error} />
      <fieldset>
        <legend>{PROGRAMS.agents}</legend>
        {agents.isPending ? <Loading /> : null}
        {agents.data && sorted.length === 0 ? (
          <p className="meta">{PROGRAMS.noAgents}</p>
        ) : null}
        <ul className="room-agents">
          {sorted.map((agent) => (
            <li key={agent.id}>
              <label>
                <input
                  type="checkbox"
                  checked={rights.agents.includes(agent.id)}
                  onChange={(e) => {
                    setRights({
                      ...rights,
                      agents: toggled(
                        rights.agents,
                        agent.id,
                        e.target.checked,
                      ),
                    });
                  }}
                />
                <span>{nameText(agent.name, 80)}</span>
              </label>
            </li>
          ))}
        </ul>
      </fieldset>
      <fieldset>
        <legend>{PROGRAMS.permissions}</legend>
        <ul className="room-agents">
          {PERMISSIONS.map((p) => (
            <li key={p}>
              <label>
                <input
                  type="checkbox"
                  checked={rights.permissions.includes(p)}
                  onChange={(e) => {
                    setRights({
                      ...rights,
                      permissions: toggled(
                        rights.permissions,
                        p,
                        e.target.checked,
                      ),
                    });
                  }}
                />
                <span>
                  {PROGRAMS.can[p].label}
                  <small>{PROGRAMS.can[p].help}</small>
                </span>
              </label>
            </li>
          ))}
        </ul>
      </fieldset>
    </>
  );
}

/** A dialog with a form, Cancel and one button that sends the form. */
function FormDialog({
  label,
  submit,
  ready,
  busy,
  onSubmit,
  onClose,
  held = false,
  children,
}: {
  label: string;
  submit: string;
  ready: boolean;
  busy: boolean;
  onSubmit: () => void;
  onClose: () => void;
  /** The dialog cannot close now. */
  held?: boolean;
  children: ReactNode;
}) {
  const form = useId();
  return (
    <Dialog
      label={label}
      onClose={() => {
        if (!held) onClose();
      }}
      actions={
        <>
          <button type="button" disabled={held} onClick={onClose}>
            Cancel
          </button>
          <button
            type="submit"
            form={form}
            className="primary"
            disabled={!ready || busy}
            aria-busy={busy}
          >
            {submit}
          </button>
        </>
      }
    >
      <form
        id={form}
        className="program-rights"
        onSubmit={(e) => {
          e.preventDefault();
          if (ready && !busy) onSubmit();
        }}
      >
        {children}
      </form>
    </Dialog>
  );
}

/** Change the agents and the permissions of a program. */
export function ChangeDialog({
  program,
  onClose,
}: {
  program: ConnectedProgram;
  onClose: () => void;
}) {
  const client = useQueryClient();
  const { complete, ...fields } = useRights({
    agents: program.agents,
    permissions: program.permissions,
  });
  const change = useMutation({
    mutationFn: () => programsApi.change(program.id, fields.rights),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: programsKey });
      onClose();
    },
  });
  return (
    <FormDialog
      label={`${PROGRAMS.change} ${nameText(program.name, MAX_NAME)}`}
      submit="Save"
      ready={complete}
      busy={change.isPending}
      onSubmit={change.mutate}
      onClose={onClose}
    >
      <ErrorMessage error={change.error} />
      <RightsFields {...fields} />
    </FormDialog>
  );
}

/** Make a token, then show its value one time. */
export function TokenDialog({ onClose }: { onClose: () => void }) {
  const client = useQueryClient();
  const id = useId();
  const [name, setName] = useState("");
  const [days, setDays] = useState<number | null>(FIRST_DAYS);
  const { complete, ...fields } = useRights({
    agents: [],
    permissions: ["message"],
  });
  const make = useMutation({
    mutationFn: () =>
      programsApi.makeToken({ name: name.trim(), days, ...fields.rights }),
    // The value stays only while this dialog is open.
    gcTime: 0,
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: programsKey });
    },
  });
  if (make.data)
    return <TokenValue token={make.data.token} onClose={onClose} />;
  return (
    <FormDialog
      label={PROGRAMS.newToken}
      submit="Create token"
      ready={complete && name.trim() !== ""}
      busy={make.isPending}
      onSubmit={make.mutate}
      // The app can have the token already: a close would lose its value.
      held={make.isPending}
      onClose={onClose}
    >
      <p className="meta">{PROGRAMS.tokenHelp}</p>
      <ErrorMessage error={make.error} />
      <div className="field">
        <label htmlFor={`${id}-name`}>{PROGRAMS.name}</label>
        <input
          id={`${id}-name`}
          type="text"
          value={name}
          maxLength={MAX_NAME}
          autoComplete="off"
          onChange={(e) => {
            setName(e.target.value);
          }}
        />
      </div>
      <RightsFields {...fields} />
      <div className="field">
        <label htmlFor={`${id}-days`}>{PROGRAMS.days}</label>
        <select
          id={`${id}-days`}
          value={String(days)}
          onChange={(e) => {
            setDays(e.target.value === "null" ? null : Number(e.target.value));
          }}
        >
          {PROGRAMS.dayChoices.map(([value, label]) => (
            <option key={label} value={String(value)}>
              {label}
            </option>
          ))}
        </select>
      </div>
    </FormDialog>
  );
}

/** The value of a new token. Only "Done" closes it: Escape would lose it. */
function TokenValue({
  token,
  onClose,
}: {
  token: string;
  onClose: () => void;
}) {
  const copy = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    copy.current?.focus();
  }, []);
  return (
    <Dialog
      label={PROGRAMS.newToken}
      onClose={() => undefined}
      actions={
        <button type="button" className="primary" onClick={onClose}>
          Done
        </button>
      }
    >
      <p>{PROGRAMS.tokenOnce}</p>
      <CopyText text={token} name={PROGRAMS.token} button={copy} />
    </Dialog>
  );
}
