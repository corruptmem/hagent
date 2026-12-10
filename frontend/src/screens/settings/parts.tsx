import { useId, useState, type ReactNode } from "react";
import { Toggletip } from "../../components/Explain";
import { helpContent, helpId } from "../../components/helpProps";
import { Icon } from "../../components/ui";
import { numberText, text } from "./model";
import { SettingsError } from "./SettingsForm";
import { usePatch, type Changes } from "./usePatch";

/** The Save of a whole card, for a card with no field that saves itself. */
export interface CardSave {
  dirty: boolean;
  /** Why the card cannot be saved now. It shows beside Save and blocks it. */
  blocked?: string | undefined;
  onSave: () => void;
  busy: boolean;
  error: unknown;
}

/** A card of a settings page (TASK-231.4): a title, its fields and at most
 * one Save. */
export function SettingCard({
  title,
  help,
  aside,
  save,
  children,
}: {
  title: string;
  help?: ReactNode;
  /** A short text at the right of the title. */
  aside?: ReactNode;
  save?: CardSave;
  children: ReactNode;
}) {
  const id = useId();
  return (
    <section className="card setting-card" aria-labelledby={id}>
      <header className="setting-card-head">
        <h2 id={id}>{title}</h2>
        {help ? <Toggletip name={title}>{help}</Toggletip> : null}
        {aside ? <span className="setting-card-aside">{aside}</span> : null}
      </header>
      <div className="setting-card-body">
        {children}
        {save ? <SettingsError error={save.error} /> : null}
      </div>
      {save ? (
        <footer className="setting-card-foot">
          <span className="setting-card-blocked" role="status">
            {save.blocked}
          </span>
          <button
            type="button"
            className="primary"
            disabled={!save.dirty || save.blocked !== undefined || save.busy}
            aria-busy={save.busy}
            onClick={save.onSave}
          >
            Save<span className="visually-hidden">: {title}</span>
          </button>
        </footer>
      ) : null}
    </section>
  );
}

/**
 * The help text and the default of a control for a screen reader. The
 * screen shows no "Default:" line: the help text is in the "?" toggletip,
 * and the default is in the title of "Revert to default".
 */
export function HiddenHelp({
  path,
  defaultText,
}: {
  path: string;
  defaultText: string;
}) {
  return (
    <span className="visually-hidden" id={helpId(path)}>
      {helpContent(text(path))} Default: {defaultText}.
    </span>
  );
}

/**
 * A number that saves itself: its own Save, and "Revert to default" when
 * the stored value differs from the default. An empty field also means the
 * default. `change` makes the settings change from the new value (null:
 * the default) and the newest stored settings.
 */
export function NumberSetting({
  path,
  stored,
  defaultValue,
  change,
  min,
  max,
  step = 1,
}: {
  path: string;
  stored: number | null;
  defaultValue: number | null;
  change: (value: number | null) => Changes;
  min: number;
  max?: number;
  step?: number | "any";
}) {
  const patch = usePatch();
  const [draft, setDraft] = useState<string | null>(null);
  const entry = text(path);
  const current = numberText(stored ?? defaultValue);
  const value = draft ?? current;
  const dirty = draft !== null && draft.trim() !== current;
  const modified = stored !== null && stored !== defaultValue;
  const send = (next: number | null) => {
    patch.mutate(change(next), {
      onSuccess: () => {
        setDraft(null);
      },
    });
  };
  return (
    <form
      className="field setting-field"
      aria-label={entry.label}
      onSubmit={(e) => {
        e.preventDefault();
        if (dirty) send(value.trim() ? Number(value) : null);
      }}
    >
      <div className="field-label">
        <label htmlFor={path}>{entry.label}</label>
        <Toggletip name={entry.label}>
          {helpContent(entry)} Default: {numberText(defaultValue)}.
        </Toggletip>
      </div>
      <div className="setting-control">
        <input
          id={path}
          type="number"
          aria-describedby={helpId(path)}
          min={min}
          max={max}
          step={step}
          value={value}
          readOnly={patch.isPending}
          onChange={(e) => {
            setDraft(e.target.value);
          }}
        />
        {modified ? (
          <button
            type="button"
            disabled={patch.isPending}
            title={`Revert to the default (${numberText(defaultValue)})`}
            onClick={() => {
              send(null);
            }}
          >
            <Icon name="revert" size={14} />
            Revert to default
            <span className="visually-hidden">: {entry.label}</span>
          </button>
        ) : null}
        <button
          type="submit"
          className="primary"
          disabled={!dirty || patch.isPending}
          aria-busy={patch.isPending}
        >
          Save<span className="visually-hidden">: {entry.label}</span>
        </button>
      </div>
      <HiddenHelp path={path} defaultText={numberText(defaultValue)} />
      <SettingsError error={patch.error} />
    </form>
  );
}
