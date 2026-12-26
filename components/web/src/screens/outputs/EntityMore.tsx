import { useState } from "react";
import { outputImageUrl } from "../../api/outputs";
import { nameText } from "../../components/plainText";
import {
  detailText,
  imageHash,
  lightColor,
  positionText,
  todoItems,
  type TodoItem,
} from "./values";

/**
 * What a row of the /outputs panel shows below its one value (TASK-272): the
 * facts of a climate, fan or light entity, the items of a to-do list, the picture of
 * an image, and the position of a tracker behind a press. The texts are from
 * the agent or from a person: they show as text only. There is no control,
 * because a person changes an input in HA.
 */
export function EntityMore({
  agentId,
  entity,
  unit,
}: {
  agentId: string;
  entity: {
    key: string;
    name: string;
    platform: string;
    value: unknown;
    available?: boolean;
  };
  unit: string | null;
}) {
  const { key, name, platform, value } = entity;
  if (entity.available === false) return null;
  switch (platform) {
    case "climate":
    case "fan": {
      const detail = detailText(platform, value, unit);
      return detail ? (
        <p className="entity-more muted">{nameText(detail, 200)}</p>
      ) : null;
    }
    case "light": {
      const detail = detailText(platform, value, unit);
      const color = lightColor(value);
      return detail || color ? (
        <p className="entity-more entity-light muted">
          {color ? (
            <span
              className="entity-swatch"
              role="img"
              aria-label={`Colour ${color}`}
              title={color}
              style={{ backgroundColor: color }}
            />
          ) : null}
          {detail ? <span>{nameText(detail, 200)}</span> : null}
        </p>
      ) : null;
    }
    case "todo":
      return <Todo name={name} items={todoItems(value)} />;
    case "image": {
      const hash = imageHash(value);
      const url = hash === null ? null : outputImageUrl(agentId, key, hash);
      // The key: a new picture gets a new try after a failed one.
      return url ? <Picture key={url} url={url} name={name} /> : null;
    }
    case "device_tracker": {
      const position = positionText(value);
      return position ? <Position text={position} /> : null;
    }
    default:
      return null;
  }
}

/** The open items that show at first. */
const TODO_SHOWN = 5;

function Todo({ name, items }: { name: string; items: TodoItem[] }) {
  const [all, setAll] = useState(false);
  const ordered = [
    ...items.filter((i) => !i.done),
    ...items.filter((i) => i.done),
  ];
  const first = ordered.filter((i) => !i.done).slice(0, TODO_SHOWN);
  const shown = all ? ordered : first;
  const rest = ordered.length - first.length;
  if (!ordered.length) return null;
  return (
    <div className="entity-more">
      {shown.length ? (
        <ul className="entity-todo" aria-label={`Items of ${name}`}>
          {shown.map((i) => (
            <li key={i.id} className={i.done ? "done" : undefined}>
              <span className="entity-todo-mark" aria-hidden="true">
                {i.done ? "✓" : "○"}
              </span>
              <span className="entity-todo-text">
                {i.done ? (
                  <span className="visually-hidden">Completed: </span>
                ) : null}
                <span className="entity-todo-summary">
                  {nameText(i.summary, 255)}
                </span>
                {i.due ? (
                  <span className="muted" title={i.dueTitle}>
                    {" "}
                    · due {i.due}
                  </span>
                ) : null}
                {all && i.description ? (
                  <span className="entity-todo-note">
                    {nameText(i.description, 1000)}
                  </span>
                ) : null}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {rest ? (
        <button
          type="button"
          className="link entity-more-button"
          aria-expanded={all}
          onClick={() => {
            setAll(!all);
          }}
        >
          {all ? "Show less" : `Show ${String(rest)} more`}
        </button>
      ) : null}
    </div>
  );
}

function Picture({ url, name }: { url: string; name: string }) {
  const [failed, setFailed] = useState(false);
  return (
    <div className="entity-more">
      {failed ? (
        <span className="muted">The picture did not load.</span>
      ) : (
        <img
          className="entity-picture"
          src={url}
          alt={nameText(name, 120)}
          loading="lazy"
          onError={() => {
            setFailed(true);
          }}
        />
      )}
    </div>
  );
}

function Position({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="entity-more">
      <button
        type="button"
        className="link entity-more-button"
        aria-expanded={open}
        onClick={() => {
          setOpen(!open);
        }}
      >
        {open ? "Hide the position" : "Show the position"}
      </button>
      {open ? <p className="entity-position">{text}</p> : null}
    </div>
  );
}
