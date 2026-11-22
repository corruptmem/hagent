import { useState } from "react";

// A JSON value as a tree of folding nodes (task-45). A node renders its
// children only while it is open, and at most CHILD_PAGE children at a
// time, so a large file stays fast.

const CHILD_PAGE = 200;

type Json = null | boolean | number | string | Json[] | { [key: string]: Json };

function Leaf({ value }: { value: Json }) {
  if (value === null) return <span className="ws-json-null">null</span>;
  if (typeof value === "string")
    return <span className="ws-json-string">{JSON.stringify(value)}</span>;
  if (typeof value === "number")
    return <span className="ws-json-number">{String(value)}</span>;
  return (
    <span className="ws-json-bool">{value === true ? "true" : "false"}</span>
  );
}

function Name({ name }: { name: string | null }) {
  return name === null ? null : (
    <>
      <span className="ws-json-key">{name}</span>:{" "}
    </>
  );
}

function Node({
  name,
  value,
  open: initial,
}: {
  name: string | null;
  value: Json;
  open: boolean;
}) {
  const [open, setOpen] = useState(initial);
  const [shown, setShown] = useState(CHILD_PAGE);
  if (value === null || typeof value !== "object") {
    return (
      <div className="ws-json-leaf">
        <Name name={name} />
        <Leaf value={value} />
      </div>
    );
  }
  const isArray = Array.isArray(value);
  const entries: [string, Json][] = isArray
    ? value.map((v, i) => [String(i), v])
    : Object.entries(value);
  const summary = isArray
    ? `[${entries.length} ${entries.length === 1 ? "item" : "items"}]`
    : `{${entries.length} ${entries.length === 1 ? "key" : "keys"}}`;
  return (
    <details
      className="ws-json-node"
      open={open}
      onToggle={(event) => {
        setOpen(event.currentTarget.open);
      }}
    >
      <summary>
        <Name name={name} />
        <span className="ws-json-summary">{summary}</span>
      </summary>
      {open ? (
        <div className="ws-json-children">
          {entries.slice(0, shown).map(([key, child]) => (
            <Node
              key={key}
              name={isArray ? key : JSON.stringify(key)}
              value={child}
              open={false}
            />
          ))}
          {entries.length > shown ? (
            <button
              type="button"
              className="link"
              onClick={() => {
                setShown(shown + CHILD_PAGE);
              }}
            >
              Show {Math.min(CHILD_PAGE, entries.length - shown)} more of{" "}
              {entries.length - shown}
            </button>
          ) : null}
        </div>
      ) : null}
    </details>
  );
}

/** A parsed JSON value. The top node starts open. */
export function JsonTree({ value }: { value: unknown }) {
  return (
    <div className="ws-json" role="group" aria-label="JSON tree">
      <Node name={null} value={value as Json} open />
    </div>
  );
}
