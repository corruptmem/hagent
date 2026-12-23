import { useState, type KeyboardEvent, type ReactNode } from "react";
import type { Provider } from "../../../api/types";
import { helpId } from "../../../components/helpProps";
import { Icon } from "../../../components/ui";
import { NOTES } from "../../../help";
import { PROVIDER_NAMES, text } from "../model";
import { SelfSaving } from "../parts";
import { usePatch, type Changes } from "../usePatch";
import { ANY_MODEL, type Parsed } from "./modelEntries";

/** One chip: a model or a pattern. */
export interface ModelChip {
  key: string;
  provider?: Provider;
  model: string;
}

/**
 * A set of models as chips that saves itself. `fixed` chips have a lock
 * and no remove button. The box at the end adds an entry with Enter or
 * with Add. Save also adds a text that is still in the box.
 */
export function ModelSet<T>({
  path,
  stored,
  defaultValue,
  defaultText,
  fixed = [],
  chip,
  parse,
  add = (list, item) => [...list, item],
  remove = (list, index) => list.filter((_, i) => i !== index),
  change,
  placeholder,
  bare = false,
  suggestions,
}: {
  path: string;
  stored: readonly T[] | null;
  defaultValue: readonly T[];
  defaultText: string;
  fixed?: readonly ModelChip[];
  chip: (item: T) => ModelChip;
  parse: (typed: string) => Parsed<T>;
  add?: (list: readonly T[], item: T) => T[];
  remove?: (list: readonly T[], index: number) => T[];
  change: (list: T[] | null) => Changes;
  placeholder: string;
  /** The card names the set, so it shows no label of its own. */
  bare?: boolean;
  /** A datalist with the ID that it gets. */
  suggestions?: (id: string) => ReactNode;
}) {
  const patch = usePatch();
  const [draft, setDraft] = useState<readonly T[] | null>(null);
  const [typed, setTyped] = useState("");
  const [problem, setProblem] = useState<string>();
  const entry = text(path);
  const name = entry.name ?? entry.label;
  const keysOf = (list: readonly T[]) => list.map((item) => chip(item).key);
  const current = stored ?? defaultValue;
  const list = draft ?? current;
  const same = (a: readonly T[], b: readonly T[]) =>
    keysOf(a).join("\n") === keysOf(b).join("\n");
  const listId = `${path}-suggestions`;

  /** The list with the typed text, or undefined when the text is wrong. */
  function withTyped(): readonly T[] | undefined {
    if (!typed.trim()) return list;
    const result = parse(typed);
    if ("problem" in result) {
      setProblem(result.problem);
      return undefined;
    }
    const { key } = chip(result.value);
    if ([...fixed.map((f) => f.key), ...keysOf(list)].includes(key)) {
      setProblem(NOTES.modelListed);
      return undefined;
    }
    setProblem(undefined);
    setTyped("");
    return add(list, result.value);
  }
  const addTyped = () => {
    const next = withTyped();
    if (next) setDraft(next);
  };
  const send = (next: readonly T[] | null) => {
    patch.mutate(
      change(next === null || same(next, defaultValue) ? null : [...next]),
      {
        onSuccess: () => {
          setDraft(null);
        },
      },
    );
  };
  return (
    <SelfSaving
      path={path}
      name={name}
      bare={bare}
      defaultText={defaultText}
      dirty={Boolean(typed.trim()) || !same(list, current)}
      modified={stored !== null && !same(stored, defaultValue)}
      busy={patch.isPending}
      error={patch.error}
      onSave={() => {
        const next = withTyped();
        if (!next) return;
        setDraft(next);
        send(next);
      }}
      onRevert={() => {
        setTyped("");
        setProblem(undefined);
        send(null);
      }}
    >
      <div className="model-set">
        <ul aria-label={name}>
          {fixed.map((item) => (
            <li key={item.key} className="set-chip set-chip-fixed">
              <ChipText item={item} />
              <span title="Built in" className="set-chip-lock">
                <Icon name="lock" size={13} />
                <span className="visually-hidden">Built in</span>
              </span>
            </li>
          ))}
          {list.map((value, index) => {
            const item = chip(value);
            // The only entry "*" stays: an empty list also means each model.
            const last = list.length === 1 && item.key === ANY_MODEL;
            return (
              <li key={item.key} className="set-chip set-chip-added">
                <ChipText item={item} />
                {last ? null : (
                  <button
                    type="button"
                    aria-label={`Remove ${item.key}`}
                    title="Remove"
                    disabled={patch.isPending}
                    onClick={() => {
                      setDraft(remove(list, index));
                    }}
                  >
                    <Icon name="cross" size={12} />
                  </button>
                )}
              </li>
            );
          })}
        </ul>
        <div className="model-set-add">
          <Icon name="search" size={14} />
          <input
            type="text"
            autoComplete="off"
            autoCapitalize="none"
            spellCheck={false}
            aria-label={`Add to ${name}`}
            aria-describedby={helpId(path)}
            aria-invalid={problem !== undefined}
            placeholder={placeholder}
            list={suggestions ? listId : undefined}
            value={typed}
            readOnly={patch.isPending}
            onChange={(e) => {
              setTyped(e.target.value);
              setProblem(undefined);
            }}
            onKeyDown={(e: KeyboardEvent) => {
              if (e.key !== "Enter" || !typed.trim()) return;
              // Enter adds the entry. It does not save the form.
              e.preventDefault();
              addTyped();
            }}
          />
          {suggestions?.(listId)}
          {typed.trim() ? (
            <button type="button" onClick={addTyped}>
              Add
            </button>
          ) : null}
        </div>
      </div>
      {problem ? (
        <small className="error" role="alert">
          {problem}
        </small>
      ) : null}
    </SelfSaving>
  );
}

function ChipText({ item }: { item: ModelChip }) {
  return (
    <>
      {item.provider ? (
        <span className="model-provider">{PROVIDER_NAMES[item.provider]}</span>
      ) : null}
      <code>{item.model}</code>
      {item.key === ANY_MODEL ? (
        <span className="model-provider">any model</span>
      ) : null}
    </>
  );
}
