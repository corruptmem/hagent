import { useState, type ReactNode } from "react";
import type {
  EffectivePrompt,
  ModelRef,
  PromptLevel,
  ReasoningEffort,
  ValidationIssue,
} from "../api/types";
import { PROVIDERS } from "../api/types";
import { ModifiedMark } from "./defaults";
import { useDefault } from "./defaultsContext";
import { helpId } from "./helpProps";
import { NOTES } from "../help";

/** "Default: <value>." with one full stop, also when the value ends with one. */
function defaultSentence(text: string): string {
  return `Default: ${text}${text.endsWith(".") ? "" : "."}`;
}

interface FieldProps {
  path: string;
  label: string;
  issues?: ValidationIssue[];
  help?: ReactNode;
  /** The field name in the reset button label. Default: label, else path. */
  name?: string;
  children: ReactNode;
}

/**
 * A label, a control, help text and the validation messages of one field.
 * Inside a `DefaultsProvider`, it also shows the "modified" mark, the
 * default value and a reset button (see `defaults.tsx`).
 */
export function Field({
  path,
  label,
  issues = [],
  help,
  name,
  children,
}: FieldProps) {
  const fieldName = name ?? (label || path);
  const state = useDefault(path, fieldName);
  const classes = ["field"];
  if (issues.length) classes.push("invalid");
  if (state?.modified) classes.push("is-modified");
  return (
    <div className={classes.join(" ")}>
      {label || state?.modified ? (
        <div className="field-label">
          {label ? <label htmlFor={path}>{label}</label> : null}
          <ModifiedMark state={state} name={fieldName} />
        </div>
      ) : null}
      {children}
      {help || state ? (
        <small className="help" id={helpId(path)}>
          {help}
          {help && state ? " " : null}
          {state ? defaultSentence(state.defaultText) : null}
        </small>
      ) : null}
      {issues.map((issue, i) => (
        <small key={i} className="error" role="alert">
          {issue.msg}
        </small>
      ))}
    </div>
  );
}

interface Common<T> {
  path: string;
  value: T;
  onChange: (value: T) => void;
  disabled?: boolean;
}

export function TextInput({
  path,
  value,
  onChange,
  disabled = false,
  multiline = false,
}: Common<string> & { multiline?: boolean }) {
  return multiline ? (
    <textarea
      id={path}
      data-path={path}
      aria-describedby={helpId(path)}
      rows={8}
      value={value}
      disabled={disabled}
      onChange={(e) => {
        onChange(e.target.value);
      }}
    />
  ) : (
    <input
      id={path}
      data-path={path}
      aria-describedby={helpId(path)}
      type="text"
      value={value}
      disabled={disabled}
      onChange={(e) => {
        onChange(e.target.value);
      }}
    />
  );
}

/** A number field that can be empty. Empty means `null`. */
export function OptionalNumberInput({
  path,
  value,
  onChange,
  disabled = false,
  step = 1,
  min,
  max,
  placeholder,
}: Common<number | null> & {
  step?: number;
  min?: number;
  max?: number;
  placeholder?: string;
}) {
  const shown = value === null ? "" : String(value);
  const [text, setText] = useState(shown);
  const [last, setLast] = useState(value);
  if (value !== last) {
    setLast(value);
    setText(shown);
  }
  return (
    <input
      id={path}
      data-path={path}
      aria-describedby={helpId(path)}
      type="number"
      step={step}
      min={min}
      max={max}
      placeholder={placeholder}
      value={text}
      disabled={disabled}
      onChange={(e) => {
        setText(e.target.value);
        if (e.target.value.trim() === "") {
          setLast(null);
          onChange(null);
          return;
        }
        const parsed = Number(e.target.value);
        if (Number.isFinite(parsed)) {
          setLast(parsed);
          onChange(parsed);
        }
      }}
    />
  );
}

export function NumberInput({
  path,
  value,
  onChange,
  disabled = false,
  step = 1,
  min,
  max,
}: Common<number> & { step?: number; min?: number; max?: number }) {
  const [text, setText] = useState(String(value));
  const [last, setLast] = useState(value);
  if (value !== last) {
    setLast(value);
    setText(String(value));
  }
  return (
    <input
      id={path}
      data-path={path}
      aria-describedby={helpId(path)}
      type="number"
      step={step}
      min={min}
      max={max}
      value={text}
      disabled={disabled}
      onChange={(e) => {
        setText(e.target.value);
        const parsed = Number(e.target.value);
        if (e.target.value.trim() !== "" && Number.isFinite(parsed)) {
          setLast(parsed);
          onChange(parsed);
        }
      }}
    />
  );
}

export function Select<T extends string>({
  path,
  value,
  onChange,
  options,
  labels,
  disabled = false,
}: Common<T> & {
  options: readonly T[];
  /** The text of each option. Default: the value. */
  labels?: Partial<Record<T, string>>;
}) {
  return (
    <select
      id={path}
      data-path={path}
      aria-describedby={helpId(path)}
      value={value}
      disabled={disabled}
      onChange={(e) => {
        onChange(e.target.value as T);
      }}
    >
      {options.map((o) => (
        <option key={o} value={o}>
          {labels?.[o] ?? o}
        </option>
      ))}
    </select>
  );
}

export function Checkbox({
  path,
  label,
  value,
  onChange,
  disabled = false,
  help,
}: Common<boolean> & { label: string; help?: ReactNode }) {
  const state = useDefault(path, label);
  const box = (
    <label className="checkbox">
      <input
        id={path}
        data-path={path}
        type="checkbox"
        aria-describedby={state || help ? helpId(path) : undefined}
        checked={value}
        disabled={disabled}
        onChange={(e) => {
          onChange(e.target.checked);
        }}
      />
      {label}
    </label>
  );
  if (!state && !help) return box;
  return (
    <div
      className={
        state?.modified ? "checkbox-field is-modified" : "checkbox-field"
      }
    >
      {box}
      {state ? <ModifiedMark state={state} name={label} /> : null}
      <small className="help" id={helpId(path)}>
        {help}
        {help && state ? " " : null}
        {state ? defaultSentence(state.defaultText) : null}
      </small>
    </div>
  );
}

/**
 * A JSON text area. It calls `onChange` only with valid JSON, and reports
 * whether the text is valid with `onValidity`, so that the form can block
 * the save.
 */
export function JsonField({
  path,
  value,
  onChange,
  onValidity,
  disabled = false,
}: Common<unknown> & { onValidity: (path: string, valid: boolean) => void }) {
  const [text, setText] = useState(() => JSON.stringify(value, null, 2));
  const [error, setError] = useState<string | null>(null);
  return (
    <>
      <textarea
        id={path}
        data-path={path}
        aria-describedby={helpId(path)}
        className="json"
        rows={6}
        value={text}
        disabled={disabled}
        spellCheck={false}
        onChange={(e) => {
          setText(e.target.value);
          try {
            const parsed: unknown = JSON.parse(e.target.value);
            setError(null);
            onValidity(path, true);
            onChange(parsed);
          } catch (err) {
            setError(err instanceof Error ? err.message : String(err));
            onValidity(path, false);
          }
        }}
      />
      {error ? (
        <small className="error" role="alert">
          Not valid JSON: {error}
        </small>
      ) : null}
    </>
  );
}

/** A provider and a model name. `null` is "not set" when `optional`. */
export function ModelField({
  path,
  value,
  onChange,
  label,
  optional = false,
  emptyLabel = "Not set",
  inheritedEffort = null,
}: Common<ModelRef | null> & {
  /** The field name in the control names, for example "Chat model". */
  label: string;
  optional?: boolean;
  emptyLabel?: string;
  /**
   * The reasoning effort that the unset model uses now (the chat effort).
   * "Set" copies it into the new reference, so the effort does not change
   * without notice.
   */
  inheritedEffort?: ReasoningEffort | null;
}) {
  const enabled = value !== null;
  return (
    <div className="model" data-path={path}>
      {optional ? (
        <label className="checkbox">
          <input
            type="checkbox"
            aria-label={`${label}: set`}
            aria-describedby={helpId(path)}
            checked={enabled}
            onChange={(e) => {
              onChange(
                e.target.checked
                  ? {
                      provider: "openai",
                      model: "",
                      ...(inheritedEffort
                        ? { reasoning_effort: inheritedEffort }
                        : {}),
                    }
                  : null,
              );
            }}
          />
          Set
        </label>
      ) : null}
      {value ? (
        <>
          <select
            id={path}
            data-path={`${path}.provider`}
            aria-label={`${label}: provider`}
            aria-describedby={helpId(path)}
            value={value.provider}
            onChange={(e) => {
              onChange({
                ...value,
                provider: e.target.value as ModelRef["provider"],
              });
            }}
          >
            {PROVIDERS.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
          <input
            type="text"
            data-path={`${path}.model`}
            aria-label={`${label}: model name`}
            aria-describedby={helpId(path)}
            placeholder="Model name"
            value={value.model}
            onChange={(e) => {
              onChange({ ...value, model: e.target.value });
            }}
          />
        </>
      ) : (
        <span className="muted">{emptyLabel}</span>
      )}
    </div>
  );
}

const LEVEL_NAMES: Record<PromptLevel, string> = NOTES.promptLevels;

/**
 * A prompt text that replaces an inherited text (task-26). `null` means
 * "not set": the field then shows the inherited text read-only. "Write own
 * text" starts from the inherited text. "Use inherited text" clears the
 * field again.
 */
export function PromptField({
  path,
  value,
  onChange,
  inherited,
  disabled = false,
}: Common<string | null> & { inherited: EffectivePrompt | undefined }) {
  const own = value !== null;
  const source = inherited
    ? LEVEL_NAMES[inherited.level]
    : NOTES.promptNextLevel;
  return (
    <>
      <textarea
        id={path}
        data-path={path}
        rows={8}
        value={own ? value : (inherited?.text ?? "")}
        readOnly={!own}
        disabled={disabled}
        aria-describedby={`${path}-source ${helpId(path)}`}
        onChange={(e) => {
          onChange(e.target.value);
        }}
      />
      <div className="row">
        <small id={`${path}-source`} className="muted">
          {own ? NOTES.promptOwn : NOTES.promptInherited(source)}
        </small>
        {own ? (
          <button
            type="button"
            className="link"
            disabled={disabled}
            onClick={() => {
              onChange(null);
            }}
          >
            Use inherited text
          </button>
        ) : (
          <button
            type="button"
            className="link"
            disabled={disabled || !inherited}
            onClick={() => {
              onChange(inherited?.text ?? "");
            }}
          >
            Write own text
          </button>
        )}
      </div>
    </>
  );
}
