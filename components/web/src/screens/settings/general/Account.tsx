import { useMutation, useQuery } from "@tanstack/react-query";
import { sessionQuery, signOut } from "../../../api/session";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { Loading } from "../../../components/ui";
import { ACCOUNT } from "../../../help";
import { SettingCard } from "../parts";

/** The person who signed in with HA, and the sign-out (TASK-267.1). */
export function Account() {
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
