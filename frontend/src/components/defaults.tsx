import { formatValue } from "./defaultsContext";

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
