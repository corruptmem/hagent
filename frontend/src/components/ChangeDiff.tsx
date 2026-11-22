import type { ApprovalDiff } from "../api/types";
import { TableWrap } from "./ui";

function show(value: unknown): string {
  if (value === null || value === undefined) return "(none)";
  if (typeof value === "string") return value;
  return JSON.stringify(value, null, 2);
}

function targetText(diff: ApprovalDiff): string {
  const t = diff.target;
  const parts: string[] = [t.kind];
  const name = t.name ?? t.agent_name ?? t.store_name;
  if (typeof name === "string") parts.push(`"${name}"`);
  if (typeof t.path === "string") parts.push(t.path);
  if (typeof t.id === "string") parts.push(`(${t.id})`);
  if (typeof t.version === "number") parts.push(`at version ${t.version}`);
  return parts.join(" ");
}

/**
 * The change of a held `manage` call against the current state
 * (task-31.2). The app computes it from the same payload that runs after
 * an accept. A long text shows as a unified diff of its lines.
 */
export function ChangeDiff({
  diff,
}: {
  diff: ApprovalDiff | null | undefined;
}) {
  if (!diff) return null;
  return (
    <div className="change-diff">
      <p>
        Change <code>{diff.action}</code> of {targetText(diff)}:
      </p>
      <TableWrap>
        <table className="data diff" aria-label="Change">
          <thead>
            <tr>
              <th>Field</th>
              <th>Current</th>
              <th>New</th>
            </tr>
          </thead>
          <tbody>
            {diff.changes.map((change) => (
              <tr key={change.path}>
                <td>
                  <code>{change.path}</code>
                </td>
                {change.unified ? (
                  <td colSpan={2}>
                    <pre
                      className="content"
                      aria-label={`Diff of ${change.path}`}
                    >
                      {change.unified.split("\n").map((line, i) => (
                        <span
                          key={i}
                          className={
                            line.startsWith("+") && !line.startsWith("+++")
                              ? "new"
                              : line.startsWith("-") && !line.startsWith("---")
                                ? "old"
                                : undefined
                          }
                        >
                          {line}
                          {"\n"}
                        </span>
                      ))}
                    </pre>
                  </td>
                ) : (
                  <>
                    <td>
                      <pre className="old">{show(change.old)}</pre>
                    </td>
                    <td>
                      <pre className="new">{show(change.new)}</pre>
                    </td>
                  </>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </TableWrap>
    </div>
  );
}
