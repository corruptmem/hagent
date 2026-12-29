import { Link } from "@tanstack/react-router";
import { ApiError } from "../api/client";
import type { ValidationIssue } from "../api/types";
import { DEFINITION_FIELDS } from "../help";
import { visible } from "./plainText";

/** The path of an issue without list indices, for example "peers.send_to". */
function fieldPath(issue: ValidationIssue): string {
  return issue.loc
    .filter((part) => typeof part !== "number")
    .map(String)
    .join(".");
}

/** A value of a table by an own key only. An API key such as "constructor"
 * must not find Object.prototype. */
function own<T>(
  table: Readonly<Record<string, T>> | undefined,
  key: string,
): T | undefined {
  return table !== undefined && Object.hasOwn(table, key)
    ? table[key]
    : undefined;
}

/** The label of the field of an issue, with the part of the path that no
 * label covers, in the words of the form. For example "Daily budget, extra_key". */
function fieldName(
  path: string,
  labels: Readonly<Record<string, string>> | undefined,
): string {
  if (!path) return "";
  const parts = path.split(".");
  for (let n = parts.length; n > 0; n -= 1) {
    const prefix = parts.slice(0, n).join(".");
    const label = own(labels, prefix) ?? own(DEFINITION_FIELDS, prefix)?.label;
    if (label) {
      const rest = parts.slice(n).join(".");
      return rest ? `${label}, ${rest}` : label;
    }
  }
  return path;
}

/** A budget issue is a limit of the harness, not a bad field value. */
function isBudgetLimit(issue: ValidationIssue, path: string): boolean {
  return issue.type === "limit_above_setting" && path === "budget.daily_usd";
}

interface LimitContext {
  value: number;
  limit: number;
  kind: string;
}

/** The exact numbers of a `limit_above_setting` issue, or null when the
 * app is older and sends no `ctx`. */
function limitContext(issue: ValidationIssue): LimitContext | null {
  if (issue.type !== "limit_above_setting") return null;
  if (typeof issue.ctx !== "object" || issue.ctx === null) return null;
  const data = issue.ctx as Record<string, unknown>;
  const { value, limit, kind } = data;
  if (
    typeof value !== "number" ||
    !Number.isFinite(value) ||
    typeof limit !== "number" ||
    !Number.isFinite(limit) ||
    typeof kind !== "string" ||
    !kind
  )
    return null;
  return { value, limit, kind };
}

/** A number without an exponent. `String` gives the shortest text that reads
 * back as the same number, so two different numbers do not look equal. */
function decimal(value: number): string {
  const text = String(value);
  if (!/[eE]/.test(text)) return text;
  const found = /^(-?)(\d+)(?:\.(\d+))?[eE]([+-]?\d+)$/.exec(text);
  if (!found) return text;
  const sign = found[1] ?? "";
  const whole = found[2] ?? "0";
  const fraction = found[3] ?? "";
  const exponent = Number(found[4] ?? "0");
  const digits = `${whole}${fraction}`;
  const point = whole.length + exponent;
  if (point <= 0) return `${sign}0.${"0".repeat(-point)}${digits}`;
  if (point >= digits.length)
    return `${sign}${digits}${"0".repeat(point - digits.length)}`;
  return `${sign}${digits.slice(0, point)}.${digits.slice(point)}`;
}

/** A dollar amount with at least two decimals and all digits that the number
 * has, so that $2.001 and $2.00 look different. */
function usd(value: number): string {
  const text = decimal(value);
  const negative = text.startsWith("-");
  const unsigned = negative ? text.slice(1) : text;
  const [whole = "0", fraction = ""] = unsigned.split(".");
  return `${negative ? "-" : ""}$${whole}.${fraction.padEnd(2, "0")}`;
}

function kindName(kind: string): string {
  return `${kind.charAt(0).toUpperCase()}${kind.slice(1)}`;
}

function Issue({
  issue,
  labels,
}: {
  issue: ValidationIssue;
  labels: Readonly<Record<string, string>> | undefined;
}) {
  const path = fieldPath(issue);
  const shown = fieldName(path, labels);
  const prefix = shown ? <strong>{visible(shown)}: </strong> : null;
  const limit = limitContext(issue);
  if (limit && isBudgetLimit(issue, path)) {
    return (
      <>
        {prefix}
        The agent budget is {usd(limit.value)}, above the harness budget of{" "}
        {usd(limit.limit)}. Raise the harness budget in{" "}
        <Link
          to="/settings/$scope/$page"
          params={{ scope: limit.kind, page: "budget" }}
        >
          Settings › {visible(kindName(limit.kind))} agents › Budget
        </Link>
        .
      </>
    );
  }
  if (limit) {
    return (
      <>
        {prefix}
        {visible(issue.msg)} The value is {decimal(limit.value)}; the limit is{" "}
        {decimal(limit.limit)}.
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
  labels,
  heading,
}: {
  error: unknown;
  /** The labels of the fields, when the form uses other words than the
   * definition view. */
  labels?: Readonly<Record<string, string>> | undefined;
  /** The heading of the issue list, instead of the error summary. */
  heading?: string | undefined;
}) {
  if (!error) return null;
  if (error instanceof ApiError) {
    const issues = error.issues;
    if (issues.length > 0) {
      return (
        <div className="error-box" role="alert">
          <p>{visible(heading ?? `${error.message} (${error.code})`)}</p>
          <ul>
            {issues.map((issue, i) => (
              <li key={i}>
                <Issue issue={issue} labels={labels} />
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
