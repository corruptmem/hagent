import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import {
  programsApi,
  programsKey,
  programsQuery,
  type ConnectedProgram,
} from "../../../api/programs";
import { agentsQuery } from "../../../api/queries";
import { CopyText } from "../../../components/CopyText";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import {
  Dialog,
  EmptyState,
  Loading,
  StatusChip,
} from "../../../components/ui";
import { PROGRAMS } from "../../../help";
import { ago, when } from "../../inspect/format";
import { SettingCard } from "../parts";
import { Proposals } from "./Proposals";
import { ChangeDialog, TokenDialog } from "./ProgramDialogs";

type Open =
  | { type: "token" }
  | { type: "change" | "disconnect"; program: ConnectedProgram };

/** General > Connected programs (TASK-274): the programs outside hagent, what
 * each one can reach, and the way to connect one. */
export function Programs() {
  const list = useQuery(programsQuery());
  const [open, setOpen] = useState<Open | null>(null);
  const [said, setSaid] = useState("");
  const status = useRef<HTMLParagraphElement>(null);
  // The row of the program is gone, and its button with it: keep the focus.
  useEffect(() => {
    if (said) status.current?.focus();
  }, [said]);
  const show = (next: Open) => {
    setSaid("");
    setOpen(next);
  };
  const close = () => {
    setOpen(null);
  };
  const data = list.data;
  return (
    <>
      <SettingCard
        title={PROGRAMS.title}
        help={PROGRAMS.help}
        aside={
          data?.available ? (
            <button
              type="button"
              onClick={() => {
                show({ type: "token" });
              }}
            >
              {PROGRAMS.newToken}
            </button>
          ) : null
        }
      >
        <ErrorMessage error={list.error} />
        <p
          ref={status}
          className="meta program-said"
          role="status"
          tabIndex={-1}
        >
          {said}
        </p>
        {list.isPending ? (
          <Loading />
        ) : data && !data.available ? (
          <p>{PROGRAMS.loginOff}</p>
        ) : data?.programs.length === 0 ? (
          <EmptyState>{PROGRAMS.none}</EmptyState>
        ) : data ? (
          <ul className="program-list" aria-label={PROGRAMS.title}>
            {data.programs.map((program) => (
              <ProgramRow key={program.id} program={program} onOpen={show} />
            ))}
          </ul>
        ) : null}
      </SettingCard>
      <Proposals />
      {data?.available ? (
        <SettingCard title={PROGRAMS.otherCommand} help={PROGRAMS.otherHelp}>
          <CopyText
            text={`${window.location.origin}/llms.txt`}
            name={PROGRAMS.guide}
          />
        </SettingCard>
      ) : null}
      {data?.available ? (
        <SettingCard title={PROGRAMS.command} help={PROGRAMS.commandHelp}>
          <CopyText
            text={`claude mcp add --transport http hagent ${window.location.origin}/mcp`}
            name={PROGRAMS.addCommand}
          />
          <CopyText
            text="claude mcp login hagent"
            name={PROGRAMS.loginCommand}
          />
        </SettingCard>
      ) : null}
      {open?.type === "token" ? <TokenDialog onClose={close} /> : null}
      {open?.type === "change" ? (
        <ChangeDialog program={open.program} onClose={close} />
      ) : null}
      {open?.type === "disconnect" ? (
        <DisconnectDialog
          program={open.program}
          onClose={close}
          onDone={(name) => {
            close();
            setSaid(PROGRAMS.disconnected(name));
          }}
        />
      ) : null}
    </>
  );
}

function ProgramRow({
  program,
  onOpen,
}: {
  program: ConnectedProgram;
  onOpen: (open: Open) => void;
}) {
  const name = nameText(program.name, 100);
  const button = (type: "change" | "disconnect") => (
    <button
      type="button"
      className={type === "disconnect" ? "danger" : undefined}
      aria-label={`${PROGRAMS[type]} ${name}`}
      onClick={() => {
        onOpen({ type, program });
      }}
    >
      {PROGRAMS[type]}
    </button>
  );
  return (
    <li>
      <div className="program-main">
        <div className="program-head">
          <bdi className="account-name">{name}</bdi>
          {program.kind === "token" ? (
            <StatusChip>{PROGRAMS.token}</StatusChip>
          ) : null}
        </div>
        <dl className="program-facts">
          <dt>{PROGRAMS.agents}</dt>
          <dd>
            <AgentNames ids={program.agents} />
          </dd>
          <dt>{PROGRAMS.permissions}</dt>
          <dd>
            <ul>
              {program.permissions.map((p) => (
                <li key={p}>{PROGRAMS.can[p].label}</li>
              ))}
            </ul>
          </dd>
          <dt>{PROGRAMS.by}</dt>
          <dd>
            <bdi>{nameText(program.user_name, 80)}</bdi>
          </dd>
        </dl>
        <span className="meta">
          {program.used_at ? (
            <time dateTime={program.used_at} title={when(program.used_at)}>
              {PROGRAMS.used(ago(program.used_at))}
            </time>
          ) : (
            PROGRAMS.neverUsed
          )}
          {" · "}
          {program.expires_at
            ? PROGRAMS.ends(formatDate(program.expires_at, "date"))
            : PROGRAMS.neverEnds}
        </span>
      </div>
      <div className="push-actions">
        {button("change")}
        {button("disconnect")}
      </div>
    </li>
  );
}

/** The names of the agents. The access keeps the ID of a deleted agent. */
function AgentNames({ ids }: { ids: string[] }) {
  const agents = useQuery(agentsQuery());
  if (!agents.data) return null;
  const found = agents.data
    .filter((a) => ids.includes(a.id))
    .sort((a, b) => a.name.localeCompare(b.name));
  const gone = ids.length - found.length;
  return (
    <ul>
      {found.map((a) => (
        <li key={a.id}>
          <bdi>{nameText(a.name, 80)}</bdi>
        </li>
      ))}
      {gone > 0 ? (
        <li className="meta">
          {found.length > 0
            ? PROGRAMS.deletedAgents(gone)
            : PROGRAMS.noAgentLeft}
        </li>
      ) : null}
    </ul>
  );
}

function DisconnectDialog({
  program,
  onClose,
  onDone,
}: {
  program: ConnectedProgram;
  onClose: () => void;
  onDone: (name: string) => void;
}) {
  const client = useQueryClient();
  const name = nameText(program.name, 100);
  const end = useMutation({
    mutationFn: () => programsApi.disconnect(program.id),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: programsKey });
      onDone(name);
    },
  });
  return (
    <Dialog
      label={`${PROGRAMS.disconnect} ${name}`}
      onClose={onClose}
      actions={
        <>
          <button type="button" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="danger"
            disabled={end.isPending}
            aria-busy={end.isPending}
            onClick={() => {
              end.mutate();
            }}
          >
            {PROGRAMS.disconnect}
          </button>
        </>
      }
    >
      <ErrorMessage error={end.error} />
      <p>{PROGRAMS.disconnectText(name)}</p>
    </Dialog>
  );
}
