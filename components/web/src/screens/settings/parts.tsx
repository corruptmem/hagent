import { useId, useState, type ReactNode } from "react";
import { Toggletip } from "../../components/Explain";
import { helpContent, helpId } from "../../components/helpProps";
import { Icon } from "../../components/ui";
import type { ScopedSettings, SettingName } from "../../api/types";
import { has, numberText, text } from "./model";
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
  /** Default: "Save". */
  label?: string;
  /** One more action at the left of Save. */
  extra?: ReactNode;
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
          {save.extra}
          <button
            type="button"
            className="primary"
            disabled={!save.dirty || save.blocked !== undefined || save.busy}
            aria-busy={save.busy}
            onClick={save.onSave}
          >
            {save.label ?? "Save"}
            <span className="visually-hidden">: {title}</span>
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
 * A field that saves itself: a form with a label, its own Save, and
 * "Revert to default" when the stored value differs from the default.
 * `inline` puts the buttons beside the control, else they are below it.
 */
export function SelfSaving({
  path,
  name,
  controlId,
  defaultText,
  dirty,
  modified,
  busy,
  error,
  inline = false,
  bare = false,
  onSave,
  onRevert,
  children,
}: {
  path: string;
  /** The name of the field. Default: its label in the help module. */
  name?: string;
  /** The control that the label names. Without it, the label is a text. */
  controlId?: string;
  defaultText: string;
  dirty: boolean;
  modified: boolean;
  busy: boolean;
  error: unknown;
  inline?: boolean;
  /** Show no label row: the card or the control names the field. */
  bare?: boolean;
  onSave: () => void;
  onRevert: () => void;
  children: ReactNode;
}) {
  const entry = text(path);
  const label = name ?? entry.label;
  const buttons = (
    <>
      {modified ? (
        <button
          type="button"
          disabled={busy}
          title={`Revert to the default (${defaultText})`}
          onClick={onRevert}
        >
          <Icon name="revert" size={14} />
          Revert to default
          <span className="visually-hidden">: {label}</span>
        </button>
      ) : null}
      <button
        type="submit"
        className="primary"
        disabled={!dirty || busy}
        aria-busy={busy}
      >
        Save<span className="visually-hidden">: {label}</span>
      </button>
    </>
  );
  return (
    <form
      className="field setting-field"
      aria-label={label}
      data-path={path}
      onSubmit={(e) => {
        e.preventDefault();
        if (dirty && !busy) onSave();
      }}
    >
      {bare ? null : (
        <div className="field-label">
          {controlId ? (
            <label htmlFor={controlId}>{label}</label>
          ) : (
            <span className="setting-label">{label}</span>
          )}
          <Toggletip name={label}>
            {helpContent(entry)} Default: {defaultText}.
          </Toggletip>
        </div>
      )}
      {inline ? (
        <div className="setting-control">
          {children}
          {buttons}
        </div>
      ) : (
        <>
          {children}
          <div className="setting-actions">{buttons}</div>
        </>
      )}
      <HiddenHelp path={path} defaultText={defaultText} />
      <SettingsError error={error} />
    </form>
  );
}

/**
 * A number that saves itself. An empty field also means the default. A
 * number that equals the default stores null, so a later default applies.
 * `change` makes the settings change from the new value (null: the
 * default) and the newest stored settings.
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
  const current = numberText(stored ?? defaultValue);
  const value = draft ?? current;
  const send = (next: number | null) => {
    patch.mutate(change(next === defaultValue ? null : next), {
      onSuccess: () => {
        setDraft(null);
      },
    });
  };
  return (
    <SelfSaving
      path={path}
      controlId={path}
      defaultText={numberText(defaultValue)}
      dirty={draft !== null && draft.trim() !== current}
      modified={stored !== null && stored !== defaultValue}
      busy={patch.isPending}
      error={patch.error}
      inline
      onSave={() => {
        send(value.trim() ? Number(value) : null);
      }}
      onRevert={() => {
        send(null);
      }}
    >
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
    </SelfSaving>
  );
}

/** A number setting of the page by its name. It shows only when the scope
 * has the setting. */
export function PlainNumber({
  data,
  name,
  min,
  max,
  step,
}: {
  data: ScopedSettings;
  name: SettingName;
  min: number;
  max?: number;
  step?: number | "any";
}) {
  if (!has(data, name)) return null;
  return (
    <NumberSetting
      path={name}
      stored={(data.settings[name] ?? null) as number | null}
      defaultValue={(data.defaults[name] ?? null) as number | null}
      change={(value) => ({ [name]: value })}
      min={min}
      {...(max === undefined ? {} : { max })}
      {...(step === undefined ? {} : { step })}
    />
  );
}

/** An on/off setting of the page by its name, off by default. It saves
 * itself. It shows only when the scope has the setting. */
export function PlainSwitch({
  data,
  name,
}: {
  data: ScopedSettings;
  name: SettingName;
}) {
  const patch = usePatch();
  const [draft, setDraft] = useState<boolean | null>(null);
  if (!has(data, name)) return null;
  const fallback = data.defaults[name] === true;
  const stored = (data.settings[name] ?? null) as boolean | null;
  const current = stored ?? fallback;
  const send = (next: boolean) => {
    patch.mutate(
      { [name]: next === fallback ? null : next },
      {
        onSuccess: () => {
          setDraft(null);
        },
      },
    );
  };
  return (
    <SelfSaving
      path={name}
      controlId={name}
      defaultText={fallback ? "on" : "off"}
      dirty={draft !== null && draft !== current}
      modified={current !== fallback}
      busy={patch.isPending}
      error={patch.error}
      onSave={() => {
        send(draft ?? current);
      }}
      onRevert={() => {
        send(fallback);
      }}
    >
      <input
        id={name}
        type="checkbox"
        aria-describedby={helpId(name)}
        checked={draft ?? current}
        disabled={patch.isPending}
        onChange={(e) => {
          setDraft(e.target.checked);
        }}
      />
    </SelfSaving>
  );
}

/** The settings whose value is an object of numbers. */
type NumberObjectName = "record_retention" | "trace_limits";
type NumberObject = Record<string, number | null>;

/** `stored` with one new value. The other parts keep their stored value. A
 * null part means its default. With no part set, the whole setting is
 * null: the default. */
function withPart(
  stored: NumberObject | null | undefined,
  parts: readonly string[],
  part: string,
  value: number | null,
): NumberObject | null {
  const next: NumberObject = Object.fromEntries(
    parts.map((p) => [p, p === part ? value : (stored?.[p] ?? null)]),
  );
  return Object.values(next).every((v) => v === null) ? null : next;
}

/** One number field for each part of an object setting: `[part, min,
 * max]`. Each part saves itself and keeps the other parts. */
export function NumberParts({
  data,
  name,
  parts,
}: {
  data: ScopedSettings;
  name: NumberObjectName;
  parts: readonly (readonly [string, number, number])[];
}) {
  if (!has(data, name)) return null;
  const names = parts.map(([part]) => part);
  const stored = data.settings[name] as NumberObject | null | undefined;
  const defaults = data.defaults[name] as NumberObject | null | undefined;
  return parts.map(([part, min, max]) => (
    <NumberSetting
      key={part}
      path={`${name}.${part}`}
      stored={stored?.[part] ?? null}
      defaultValue={defaults?.[part] ?? null}
      change={(value) => (newest) => ({
        [name]: withPart(
          newest[name] as NumberObject | null | undefined,
          names,
          part,
          value,
        ),
      })}
      min={min}
      max={max}
    />
  ));
}
