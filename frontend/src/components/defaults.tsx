import { useState, type ReactNode } from "react";
import { Toggletip } from "./Explain";
import { getPath, setPath } from "../definition";
import {
  changesUnder,
  DefaultsContext,
  formatValue,
  type DefaultsSource,
  type DefaultState,
} from "./defaultsContext";
import { useDefault } from "./defaultsContext";
import { Dialog } from "./ui";

/** Put the defaults form context around a form. */
export function DefaultsProvider({
  source,
  children,
}: {
  source: DefaultsSource;
  children: ReactNode;
}) {
  const [pending, setPending] = useState<{
    paths: string[];
    name: string;
  } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const show = (path: string, value: unknown) =>
    source.format?.(path, value) ?? formatValue(value);
  const changes = pending
    ? changesUnder(source.values, source.defaults, pending.paths)
    : [];
  const close = () => {
    setPending(null);
    setError(null);
  };
  return (
    <DefaultsContext.Provider
      value={{
        source,
        request: (paths, name) => {
          setError(null);
          setPending({ paths, name });
        },
      }}
    >
      {children}
      {pending ? (
        <Dialog
          label={`Reset ${pending.name} to default`}
          onClose={close}
          actions={
            <>
              <button type="button" onClick={close}>
                Cancel
              </button>
              <button
                type="button"
                className="primary"
                disabled={running || changes.length === 0}
                aria-busy={running}
                onClick={() => {
                  const next = pending.paths.reduce<unknown>(
                    (acc, p) => setPath(acc, p, getPath(source.defaults, p)),
                    source.values,
                  );
                  setRunning(true);
                  Promise.resolve(source.apply(pending.paths, next))
                    .then(() => {
                      close();
                    })
                    .catch((err: unknown) => {
                      setError(
                        err instanceof Error ? err.message : String(err),
                      );
                    })
                    .finally(() => {
                      setRunning(false);
                    });
                }}
              >
                Reset
              </button>
            </>
          }
        >
          <ChangeList changes={changes} show={show} />
          {source.note ? <p className="help">{source.note}</p> : null}
          {error ? (
            <p className="error" role="alert">
              {error}
            </p>
          ) : null}
        </Dialog>
      ) : null}
    </DefaultsContext.Provider>
  );
}

/** A list of changes: path, current value and new value. */
export function ChangeList({
  changes,
  show = (_path, value) => formatValue(value),
}: {
  changes: { path: string; old: unknown; new: unknown }[];
  show?: (path: string, value: unknown) => string;
}) {
  if (changes.length === 0) return <p>Nothing changes.</p>;
  return (
    <>
      <p>These values change:</p>
      <ul className="change-list" aria-label="Changes">
        {changes.map((c) => (
          <li key={c.path}>
            <code>{c.path}</code>: {show(c.path, c.old)} →{" "}
            <strong>{show(c.path, c.new)}</strong>
          </li>
        ))}
      </ul>
    </>
  );
}

/**
 * The "modified" mark and the reset button of one field. `Field` and
 * `Checkbox` render it. Use it alone only for a control that cannot use
 * them.
 */
export function ModifiedMark({
  state,
  name,
}: {
  state: DefaultState | null;
  name: string;
}) {
  if (!state?.modified) return null;
  return (
    <span className="modified">
      <span className="badge info modified-mark">Modified</span>
      <button
        type="button"
        className="reset-field"
        disabled={state.busy}
        aria-label={`Reset ${name} to default`}
        onClick={state.reset}
      >
        Reset
      </button>
    </span>
  );
}

/**
 * A form section: a `fieldset` with a legend and a reset action for every
 * field under `paths`. The action shows only when a field differs from its
 * default.
 */
export function FormSection({
  legend,
  help,
  paths,
  children,
}: {
  legend: string;
  /** The help text of the section, in a toggletip next to the legend. */
  help?: ReactNode;
  paths: string[];
  children: ReactNode;
}) {
  const state = useDefault(paths, `the section ${legend}`);
  return (
    <fieldset>
      <legend>
        {legend}
        {help ? (
          <>
            {" "}
            <Toggletip name={legend}>{help}</Toggletip>
          </>
        ) : null}
      </legend>
      {state?.modified ? (
        <div className="section-reset">
          <button
            type="button"
            disabled={state.busy}
            aria-label={`Reset the section ${legend} to default`}
            onClick={state.reset}
          >
            Reset section
          </button>
        </div>
      ) : null}
      {children}
    </fieldset>
  );
}
