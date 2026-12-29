import { Link } from "@tanstack/react-router";
import { ApiError } from "../api/client";
import type { AgentDefinition, ValidationIssue } from "../api/types";
import { DEFINITION_FIELDS } from "../help";
import { visible } from "./plainText";

/** The path of an issue without list indices, for example "peers.send_to". */
function fieldPath(issue: ValidationIssue): string {
  return issue.loc
    .filter((part) => typeof part !== "number")
    .map(String)
    .join(".");
}

/** The label of the field of an issue, in the words of the form. */
function fieldLabel(path: string): string | null {
  if (!path) return null;
  const parts = path.split(".");
  for (let n = parts.length; n > 0; n -= 1) {
    const label = DEFINITION_FIELDS[parts.slice(0, n).join(".")]?.label;
    if (label) return label;
  }
  return null;
}

/** The limit in the message of a budget error, or null. */
function budgetLimit(issue: ValidationIssue): number | null {
  const found = /at most ([0-9]+(?:\.[0-9]+)?) USD/.exec(issue.msg);
  return found ? Number(found[1]) : null;
}

/** A budget issue is a limit of the harness, not a bad field value. */
function isBudgetLimit(issue: ValidationIssue, path: string): boolean {
  return issue.type === "limit_above_setting" && path === "budget.daily_usd";
}

function usd(value: number): string {
  return `$${value.toFixed(2)}`;
}

function kindName(kind: string): string {
  return `${kind.charAt(0).toUpperCase()}${kind.slice(1)}`;
}

function Issue({
  issue,
  definition,
}: {
  issue: ValidationIssue;
  definition: AgentDefinition | null | undefined;
}) {
  const path = fieldPath(issue);
  const label = fieldLabel(path);
  const shown = label ?? path;
  const prefix = shown ? <strong>{visible(shown)}: </strong> : null;
  if (isBudgetLimit(issue, path)) {
    const actual = definition?.budget.daily_usd;
    const limit = budgetLimit(issue);
    const kind = definition?.kind;
    const hasActual = typeof actual === "number" && Number.isFinite(actual);
    const text =
      limit !== null
        ? hasActual
          ? `The agent budget is ${usd(actual)}, above the harness budget of ${usd(limit)}.`
          : `The agent budget is above the harness budget of ${usd(limit)}.`
        : [
            hasActual ? `The agent budget is ${usd(actual)}.` : "",
            visible(issue.msg),
          ]
            .filter(Boolean)
            .join(" ");
    return (
      <>
        {prefix}
        {visible(text)} Raise the harness budget in{" "}
        {kind ? (
          <Link
            to="/settings/$scope/$page"
            params={{ scope: kind, page: "budget" }}
          >
            Settings › {visible(kindName(kind))} agents › Budget
          </Link>
        ) : (
          "Settings › Budget"
        )}
        .
      </>
    );
  }
  return (
    <>
      {prefix}
      {visible(issue.msg)}
    </>
  );
}

/** One error, as text for the user. It can quote text that nobody checked. */
export function ErrorMessage({
  error,
  definition,
}: {
  error: unknown;
  /** The definition of a refused save, to name the values that it sent. */
  definition?: AgentDefinition | null | undefined;
}) {
  if (!error) return null;
  if (error instanceof ApiError) {
    const issues = error.issues;
    if (issues.length > 0) {
      const sent = definition ?? error.definition;
      return (
        <div className="error-box" role="alert">
          <p>{visible(`${error.message} (${error.code})`)}</p>
          <ul>
            {issues.map((issue, i) => (
              <li key={i}>
                <Issue issue={issue} definition={sent} />
              </li>
            ))}
          </ul>
        </div>
      );
    }
  }
  const text =
    error instanceof ApiError
      ? `${error.message} (${error.code})`
      : error instanceof Error
        ? error.message
        : "Unknown error";
  return (
    <p className="error-box" role="alert">
      {visible(text)}
    </p>
  );
}
