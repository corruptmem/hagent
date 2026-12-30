/** The parts of a comparison (TASK-293.6): the permissions, and each field. */
import { nameText, visible } from "../components/plainText";
import { Readable } from "../components/ShowRaw";
import { StatusChip } from "../components/ui";
import { HISTORY_TEXT as TEXT } from "../help";
import type { Comparison, FieldView } from "./comparison";
import { valueText } from "./definitionChanges";

function Lines({ title, lines }: { title: string; lines: string[] }) {
  if (!lines.length) return null;
  return (
    <>
      <h3>{title}</h3>
      <ul aria-label={title}>
        {lines.map((line, i) => (
          <li key={i}>{line}</li>
        ))}
      </ul>
    </>
  );
}

/** What a restore does to the permissions, and which other fields it
 * changes. The dialog of a restore shows it. */
export function Effects({ found }: { found: Comparison }) {
  return (
    <div className="history-effects">
      {found.back.length ? (
        <div className="history-back">
          <Lines title={TEXT.back} lines={found.back} />
        </div>
      ) : (
        <p>{TEXT.noneBack}</p>
      )}
      <Lines title={TEXT.gone} lines={found.gone} />
      <Lines title={TEXT.changed} lines={found.changed} />
      {found.other.length ? (
        <p className="meta">
          {TEXT.other}: {found.other.join(", ")}
        </p>
      ) : null}
    </div>
  );
}

const show = (value: unknown) =>
  typeof value === "string" ? (
    <pre>{visible(value) || TEXT.none}</pre>
  ) : (
    <Readable value={value} />
  );

/** The new value of a field beside its old one. A long value stays closed. */
function Values({ field }: { field: FieldView }) {
  const from = valueText(field.path, field.from);
  const to = valueText(field.path, field.to);
  if (from !== null && to !== null)
    return (
      <p>
        <span className="history-old">{from}</span> → {to}
      </p>
    );
  return (
    <details>
      <summary>{TEXT.text}</summary>
      <p className="meta">{TEXT.before}</p>
      {show(field.from)}
      <p className="meta">{TEXT.after}</p>
      {show(field.to)}
    </details>
  );
}

function Items({ field }: { field: FieldView }) {
  const { added = [], removed = [] } = field;
  if (!added.length && !removed.length) return <p>{TEXT.order}</p>;
  return (
    <ul className="history-items">
      {added.map((item, i) => (
        <li key={`+${String(i)}`}>+ {item}</li>
      ))}
      {removed.map((item, i) => (
        <li key={`-${String(i)}`} className="history-old">
          − {item}
        </li>
      ))}
    </ul>
  );
}

/** Each field that differs, with the permissions marked. */
export function Fields({ found }: { found: Comparison }) {
  if (!found.fields.length) return <p className="meta">{TEXT.same}</p>;
  return (
    <ul className="history-fields">
      {found.fields.map((field) => (
        <li key={field.path}>
          <p className="history-field">
            <strong>{nameText(field.label)}</strong>
            {field.permission ? (
              <StatusChip tone="warning">{TEXT.permission}</StatusChip>
            ) : null}
          </p>
          {field.added ? <Items field={field} /> : <Values field={field} />}
        </li>
      ))}
    </ul>
  );
}
