/**
 * The tools of the composer of the machine chat (TASK-210.22): the file
 * button, the options that the agent declared, the chat model and the
 * budget of today.
 */
import { useQuery } from "@tanstack/react-query";
import { useRef } from "react";
import type {
  MachineFile,
  MachineOption,
  OptionValues,
} from "../../api/machineChat";
import { agentQuery } from "../../api/queries";
import { usageTodayQuery } from "../../api/usage";
import { BudgetBar } from "../../components/BudgetBar";
import { usd, used } from "../../components/budget";
import { formatBytes } from "../../components/format";
import { Icon } from "../../components/ui";
import { PathIcon } from "./PathIcon";
import { useMachineNav } from "./nav";

/** The most files of one message (docs/api.md). */
export const MAX_FILES = 10;

export function AttachButton({
  busy,
  disabled,
  onFiles,
}: {
  busy: boolean;
  disabled: boolean;
  onFiles: (files: File[]) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
      <button
        type="button"
        className="ghost icon-only composer-attach"
        aria-label="Attach files"
        title="Attach files"
        disabled={disabled || busy}
        aria-busy={busy}
        onClick={() => {
          input.current?.click();
        }}
      >
        <PathIcon path="M20 11l-8.5 8.5a5 5 0 0 1-7-7L13 4a3.3 3.3 0 0 1 4.7 4.7L9.4 17a1.7 1.7 0 0 1-2.4-2.4L14.5 7" />
      </button>
      <input
        ref={input}
        type="file"
        multiple
        hidden
        data-testid="attach-input"
        onChange={(e) => {
          const files = [...(e.target.files ?? [])];
          // The same file can come again.
          e.target.value = "";
          if (files.length > 0) onFiles(files);
        }}
      />
    </>
  );
}

/** The files of the next message. */
export function FileChips({
  files,
  onRemove,
}: {
  files: MachineFile[];
  onRemove: (id: string) => void;
}) {
  if (files.length === 0) return null;
  return (
    <ul className="machine-files" aria-label="Files of the message">
      {files.map((f) => (
        <li key={f.id}>
          <Icon name="file" size={14} />
          <span className="machine-file-name">{f.name}</span>
          <span className="meta">{formatBytes(f.size)}</span>
          <button
            type="button"
            className="ghost icon-only"
            aria-label={`Remove ${f.name}`}
            onClick={() => {
              onRemove(f.id);
            }}
          >
            <Icon name="cross" size={12} />
          </button>
        </li>
      ))}
    </ul>
  );
}

/** The controls that the agent declared. The labels are agent text. */
export function OptionControls({
  options,
  values,
  onChange,
}: {
  options: MachineOption[];
  values: OptionValues;
  onChange: (values: OptionValues) => void;
}) {
  if (options.length === 0) return null;
  const controls = options.map((o) => {
    const value = values[o.key] ?? o.default;
    return o.type === "toggle" ? (
      <button
        key={o.key}
        type="button"
        role="switch"
        aria-checked={value === true}
        className="machine-option"
        onClick={() => {
          onChange({ ...values, [o.key]: value !== true });
        }}
      >
        {o.label}
      </button>
    ) : (
      <select
        key={o.key}
        className="machine-option"
        aria-label={o.label}
        title={o.label}
        value={String(value)}
        onChange={(e) => {
          onChange({ ...values, [o.key]: e.target.value });
        }}
      >
        {o.choices.map((c) => (
          <option key={c.value} value={c.value}>
            {c.label}
          </option>
        ))}
      </select>
    );
  });
  return <div className="machine-options">{controls}</div>;
}

/** The chat model of the agent. It opens the panel that changes it. */
export function ModelButton({ agentId }: { agentId: string }) {
  const nav = useMachineNav();
  const agent = useQuery(agentQuery(agentId));
  const chat = agent.data?.definition.models.chat;
  if (!chat) return null;
  return (
    <button
      type="button"
      className="ghost model-chip"
      aria-label={`Chat model: ${chat.model}`}
      title={`${chat.provider} / ${chat.model}`}
      onClick={() => {
        nav.open("permissions");
      }}
    >
      <span className="model-chip-name">{chat.model.split("/").at(-1)}</span>
    </button>
  );
}

/** The spend of today. It opens the budget panel. */
export function BudgetMeter({ agentId }: { agentId: string }) {
  const nav = useMachineNav();
  const b = useQuery(usageTodayQuery(agentId)).data?.agent;
  if (!b) return null;
  const text = `${usd(used(b))} of ${usd(b.budget_usd)} today`;
  return (
    <button
      type="button"
      className="ghost machine-budget"
      aria-label={`Budget: ${text}`}
      title={text}
      onClick={() => {
        nav.open("budget");
      }}
    >
      <BudgetBar b={b} />
      <span className="machine-budget-text" aria-hidden="true">
        {text}
      </span>
    </button>
  );
}
