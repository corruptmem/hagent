import { ApiError } from "../../api/client";
import { ErrorMessage } from "../../components/ErrorMessage";

/** An error, with the field list of `settings_invalid`. */
export function SettingsError({ error }: { error: unknown }) {
  if (
    error instanceof ApiError &&
    error.code === "settings_invalid" &&
    Array.isArray(error.details)
  ) {
    const details = error.details as { loc: unknown[]; msg: string }[];
    return (
      <div className="error-box" role="alert">
        <p>The settings are not valid:</p>
        <ul>
          {details.map((d, i) => (
            <li key={i}>
              <code>{d.loc.join(".")}</code>: {d.msg}
            </li>
          ))}
        </ul>
      </div>
    );
  }
  return <ErrorMessage error={error} />;
}
