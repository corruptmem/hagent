import { useQuery } from "@tanstack/react-query";
import {
  FLAG_ORDER,
  guardedQuery,
  operatorChanged,
  reachFirst,
  type GuardedChange,
} from "../api/guarded";
import {
  EmptyState,
  ErrorMessage,
  Loading,
  StatusChip,
} from "../components/ui";
import type { Tone } from "../components/ui";
import { GUARD_TEXT } from "../help";
import { when } from "./inspect/format";

const FLAG_TONES: Record<string, Tone> = {
  reach: "error",
  operator_section: "warning",
  judge: "warning",
  core: "info",
  goal: "info",
};

/** The class of one line of a unified diff (after the two file headers). */
function lineClass(line: string, index: number): string | undefined {
  if (index < 2) return undefined;
  if (line.startsWith("+")) return "new";
  if (line.startsWith("-")) return "old";
  return undefined;
}

/**
 * The changes of the guarded paths of a code agent (TASK-109): each change
 * with its verdict. Fixed rules of the app decide (TASK-159). An older
 * record can hold the answers of the removed judge. A change that widens
 * the reach of the agent shows first.
 */
export function GuardedChanges({ agentId }: { agentId: string }) {
  const query = useQuery(guardedQuery(agentId));
  return (
    <section aria-label={GUARD_TEXT.list}>
      <h3>{GUARD_TEXT.list}</h3>
      {query.error ? (
        <ErrorMessage error={query.error} />
      ) : !query.data ? (
        <Loading />
      ) : query.data.changes.length === 0 ? (
        <EmptyState>{GUARD_TEXT.none}</EmptyState>
      ) : (
        <>
          {query.data.changes.some(operatorChanged) ? (
            <p role="alert">
              <StatusChip tone="error">{GUARD_TEXT.operatorChanged}</StatusChip>{" "}
              {GUARD_TEXT.operatorChangedHelp}
            </p>
          ) : null}
          <ul className="guarded-changes">
            {reachFirst(query.data.changes).map((change) => (
              <Change key={change.id} change={change} />
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function Change({ change }: { change: GuardedChange }) {
  const flags = FLAG_ORDER.filter((f) => change.flags.includes(f));
  return (
    <li className="card">
      <details>
        <summary>
          {operatorChanged(change) ? (
            <>
              <StatusChip tone="error">
                {GUARD_TEXT.operatorChanged}
              </StatusChip>{" "}
            </>
          ) : null}
          <StatusChip
            tone={change.verdict === "accepted" ? "success" : "error"}
          >
            {change.verdict}
          </StatusChip>{" "}
          {flags.map((flag) => (
            <span key={flag}>
              <StatusChip tone={FLAG_TONES[flag] ?? "neutral"}>
                {GUARD_TEXT.flags[flag]}
              </StatusChip>{" "}
            </span>
          ))}
          <code>{change.path}</code>{" "}
          <span className="muted">
            {GUARD_TEXT.sources[change.source]} · {when(change.created_at)}
          </span>
        </summary>
        {change.reason ? <p>{change.reason}</p> : null}
        {change.applied ? (
          <p className="muted">
            {GUARD_TEXT.applied}: {change.applied}
          </p>
        ) : null}
        {change.answers.length > 0 ? (
          <ul aria-label={GUARD_TEXT.answers}>
            {change.answers.map((a) => (
              <li key={a.question}>
                <StatusChip
                  tone={
                    a.answer === "no"
                      ? "success"
                      : a.answer === "yes"
                        ? "error"
                        : "warning"
                  }
                >
                  {a.answer ?? GUARD_TEXT.failed}
                </StatusChip>{" "}
                {a.question}
              </li>
            ))}
          </ul>
        ) : null}
        {change.diff ? (
          <pre className="diff" aria-label={GUARD_TEXT.diff}>
            {change.diff.split("\n").map((line, index) => (
              <span key={index} className={lineClass(line, index)}>
                {line}
                {"\n"}
              </span>
            ))}
          </pre>
        ) : null}
      </details>
    </li>
  );
}
