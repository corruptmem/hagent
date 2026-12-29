import { useQuery } from "@tanstack/react-query";
import { Fragment } from "react";
import { sessionQuery, type BuildInfo } from "../api/session";
import { formatDate } from "./dateTime";

function parts({ version, commit, built_at }: BuildInfo): string[] {
  const name = version ? `hagent ${version}` : "hagent";
  const built =
    built_at && !Number.isNaN(Date.parse(built_at))
      ? `built ${formatDate(built_at, "momentYear")}`
      : null;
  if (!commit && !built) return [name, "development build"];
  return [name, commit, built].filter((part) => part != null);
}

/**
 * Which build of the app runs (TASK-285). The data comes from the app, not
 * from this bundle: an open page can be older than the app.
 */
export function BuildLine() {
  const build = useQuery(sessionQuery()).data?.build;
  if (!build) return null;
  return (
    <p className="build-line">
      {parts(build).map((part, index) => (
        <Fragment key={part}>
          {/* The dot stays with the part before it when the line wraps. */}
          {index > 0 ? "\u00a0\u00b7 " : null}
          <span>{part}</span>
        </Fragment>
      ))}
    </p>
  );
}
