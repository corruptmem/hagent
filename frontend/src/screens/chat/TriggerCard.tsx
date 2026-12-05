import { useState } from "react";
import { Icon } from "../../components/ui";
import { clockTime, when } from "../inspect/format";
import { triggerFields, triggerTitle, type TriggerBlock } from "./trigger";

// The card of one trigger fire in a turn (TASK-160, TASK-161). The card
// shows the ID, the type, the fire time and the instructions. "Details"
// opens each field that came with the fire: the delivery, the merged
// fires, the changes or events, the note and the other data.

export function TriggerCard({
  trigger,
  at,
}: {
  trigger: TriggerBlock;
  at: string | null;
}) {
  const [open, setOpen] = useState(false);
  const fields = triggerFields(trigger);
  const fired = trigger.due_at ?? at;
  return (
    <div className="trigger-card" data-testid="trigger-card">
      <div className="trigger-head">
        <span className="trigger-icon" aria-hidden="true">
          <Icon name={trigger.type === "time" ? "clock" : "bolt"} size={14} />
        </span>
        <span className="trigger-title">
          <strong>{triggerTitle(trigger)}</strong>
          <code>{trigger.id}</code>
        </span>
        {fired ? (
          <span className="meta" title={`Fire time: ${when(fired)}`}>
            {clockTime(fired)}
          </span>
        ) : null}
        <button
          type="button"
          className="ghost small"
          aria-expanded={open}
          onClick={() => {
            setOpen(!open);
          }}
        >
          Details
          <Icon name="down" size={12} />
        </button>
      </div>
      {trigger.instructions ? (
        <p className="trigger-instructions">{trigger.instructions}</p>
      ) : null}
      {open ? (
        <dl className="trigger-fields">
          {fields.map((f) => (
            <div key={f.label} className={f.code ? "code" : undefined}>
              <dt>{f.label}</dt>
              <dd>
                {f.list ? (
                  <ul>
                    {f.list.map((line, i) => (
                      <li key={i}>
                        <code>{line}</code>
                      </li>
                    ))}
                  </ul>
                ) : f.code ? (
                  <code>{f.value}</code>
                ) : (
                  f.value
                )}
              </dd>
            </div>
          ))}
        </dl>
      ) : null}
    </div>
  );
}
