import { useId, useState, type ReactNode } from "react";
import { CodeBlock } from "./ui/CodeBlock";
import { humanise, plainText } from "./readableText";
import "./ShowRaw.css";

function isPrimitive(value: unknown): boolean {
  return value === null || typeof value !== "object";
}

/**
 * A JSON value as plain text: a list of named values for an object, a
 * comma list for a list of plain values, "none" for null or an empty
 * list. No braces and no quotes.
 */
export function Readable({ value }: { value: unknown }): ReactNode {
  if (value === null || value === undefined)
    return <span className="muted">none</span>;
  if (typeof value === "string") {
    if (!value) return <span className="muted">empty</span>;
    return value.includes("\n") || value.length > 120 ? (
      <span className="readable-text">{value}</span>
    ) : (
      value
    );
  }
  if (Array.isArray(value)) {
    const list: unknown[] = value;
    if (!list.length) return <span className="muted">none</span>;
    if (list.every(isPrimitive)) return list.map(plainText).join(", ");
    return (
      <ol className="readable-list">
        {list.map((item, i) => (
          <li key={i}>
            <Readable value={item} />
          </li>
        ))}
      </ol>
    );
  }
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    if (!entries.length) return <span className="muted">empty</span>;
    return (
      <dl className="readable">
        {entries.map(([key, v]) => (
          <div key={key}>
            <dt>{humanise(key)}</dt>
            <dd>
              <Readable value={v} />
            </dd>
          </div>
        ))}
      </dl>
    );
  }
  return plainText(value);
}

/**
 * Data in a readable form, with a "Show raw" toggle for the JSON text
 * (TASK-105). The toggle starts closed. `children` replaces the default
 * readable form.
 */
export function ShowRaw({
  value,
  label,
  children,
}: {
  value: unknown;
  label?: string | undefined;
  children?: ReactNode;
}) {
  const [raw, setRaw] = useState(false);
  const id = useId();
  return (
    <div className="show-raw">
      <div className="show-raw-head">
        {label ? <span className="show-raw-label">{label}</span> : null}
        <button
          type="button"
          className="link show-raw-toggle"
          aria-expanded={raw}
          aria-controls={id}
          onClick={() => {
            setRaw(!raw);
          }}
        >
          {raw ? "Hide raw" : "Show raw"}
        </button>
      </div>
      <div id={id} className="show-raw-body">
        {raw ? (
          <CodeBlock label={label ? `${label} (raw)` : "Raw JSON"}>
            {value === undefined ? "" : JSON.stringify(value, null, 2)}
          </CodeBlock>
        ) : (
          (children ?? (
            <div className="readable-root" role="group" aria-label={label}>
              <Readable value={value} />
            </div>
          ))
        )}
      </div>
    </div>
  );
}
