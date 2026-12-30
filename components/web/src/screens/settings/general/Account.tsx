import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import {
  endSession,
  sessionQuery,
  sessionsKey,
  sessionsQuery,
  signOut,
  type LoginSession,
} from "../../../api/session";
import { formatDate } from "../../../components/dateTime";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { Loading, StatusChip } from "../../../components/ui";
import { ACCOUNT, SESSIONS } from "../../../help";
import { ago, when } from "../../inspect/format";
import { SettingCard } from "../parts";

/** The person who signed in with HA, the sign-out (TASK-267.1) and the sessions of
 * all people (TASK-293.14). */
export function Account() {
  const session = useQuery(sessionQuery());
  return (
    <>
      <Person />
      {session.data?.login ? <Sessions /> : null}
    </>
  );
}

function Person() {
  const session = useQuery(sessionQuery());
  const leave = useMutation({ mutationFn: signOut });
  const person = session.data?.person;
  return (
    <SettingCard title={ACCOUNT.title} help={ACCOUNT.help}>
      <ErrorMessage error={session.error ?? leave.error} />
      {person ? (
        <div className="account-row">
          <span className="account-name">{person.name}</span>
          <button
            type="button"
            disabled={leave.isPending}
            aria-busy={leave.isPending}
            onClick={() => {
              leave.mutate();
            }}
          >
            Sign out
          </button>
        </div>
      ) : session.data ? (
        <p>{ACCOUNT.off}</p>
      ) : session.isPending ? (
        <Loading />
      ) : null}
    </SettingCard>
  );
}

function Sessions() {
  const client = useQueryClient();
  const list = useQuery(sessionsQuery());
  const [said, setSaid] = useState("");
  const status = useRef<HTMLParagraphElement>(null);
  const end = useMutation({
    mutationFn: (session: LoginSession) => endSession(session.id),
    onSuccess: (_, session) => {
      setSaid(SESSIONS.ended(...labels(session)));
    },
    // Also after an error: the session can be gone.
    onSettled: () => client.invalidateQueries({ queryKey: sessionsKey }),
  });
  // The row of the session is gone, and its button with it: keep the focus.
  useEffect(() => {
    if (said) status.current?.focus();
  }, [said]);
  return (
    <SettingCard title={SESSIONS.title} help={SESSIONS.help}>
      <ErrorMessage error={list.error ?? end.error} />
      <p ref={status} className="meta program-said" role="status" tabIndex={-1}>
        {said}
      </p>
      {list.isPending ? <Loading /> : null}
      {list.data ? (
        <ul className="program-list" aria-label={SESSIONS.title}>
          {list.data.sessions.map((session) => {
            const [device, person] = labels(session);
            return (
              <li key={session.id}>
                <div className="program-main">
                  <div className="program-head">
                    <bdi className="account-name">{device}</bdi>
                    {session.current ? (
                      <StatusChip>{SESSIONS.current}</StatusChip>
                    ) : null}
                  </div>
                  <bdi>{person}</bdi>
                  <span className="meta">
                    <time
                      dateTime={session.used_at}
                      title={when(session.used_at)}
                    >
                      {SESSIONS.used(ago(session.used_at))}
                    </time>
                    {" · "}
                    {SESSIONS.since(formatDate(session.created_at, "date"))}
                  </span>
                </div>
                {session.current ? null : (
                  <div className="push-actions">
                    <button
                      type="button"
                      className="danger"
                      aria-label={SESSIONS.endOf(device, person)}
                      disabled={end.isPending}
                      onClick={() => {
                        setSaid("");
                        end.mutate(session);
                      }}
                    >
                      {SESSIONS.end}
                    </button>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      ) : null}
    </SettingCard>
  );
}

/** The device and the person of a session. */
function labels(session: LoginSession): [string, string] {
  return [
    session.device ?? SESSIONS.unknown,
    nameText(session.person.name, 100),
  ];
}
