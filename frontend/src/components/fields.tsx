import type { ReactNode } from "react";
import type {
  EffectivePrompt,
  PromptLevel,
  ValidationIssue,
} from "../api/types";
import { ModifiedMark } from "./defaults";
import { Toggletip } from "./Explain";
import { useDefault } from "./defaultsContext";
import { helpId } from "./helpProps";
import { NOTES } from "../help";
import "./helpTip.css";

/** "Default: <value>." with one full stop, also when the value ends with one. */
function defaultSentence(text: string): string {
  return `Default: ${text}${text.endsWith(".") ? "" : "."}`;
}

/**
 * The description of a control (TASK-105). The help text shows in the "?"
 * toggletip, so here it is only for a screen reader. The default value
 * shows as one short line.
 */
function HelpLine({
  path,
  help,
  state,
}: {
  path: string;
  help: ReactNode;
  state: { defaultText: string } | null | undefined;
}) {
  if (!help && !state) return null;
  return state ? (
    <small className="help" id={helpId(path)}>
      {help ? (
        <>
          <span className="visually-hidden">{help}</span>{" "}
        </>
      ) : null}
      {defaultSentence(state.defaultText)}
    </small>
  ) : (
    <span className="visually-hidden" id={helpId(path)}>
      {help}
    </span>
  );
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
          {label && help ? (
            <Toggletip name={fieldName}>{help}</Toggletip>
          ) : null}
          <ModifiedMark state={state} name={fieldName} />
        </div>
      ) : null}
      {!label && help ? (
        <span className="help-tip">
          <Toggletip name={fieldName}>{help}</Toggletip>
        </span>
      ) : null}
      {children}
      <HelpLine path={path} help={help} state={state} />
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
      {help ? <Toggletip name={label}>{help}</Toggletip> : null}
      {state ? <ModifiedMark state={state} name={label} /> : null}
      <HelpLine path={path} help={help} state={state} />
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
