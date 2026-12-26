import {
  useId,
  useLayoutEffect,
  useState,
  type ReactNode,
  type RefObject,
  type SyntheticEvent,
} from "react";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Icon, useMediaQuery } from "../../components/ui";
import { NOTES, ROOMS_TEXT } from "../../help";
import {
  exactCommand,
  matchCommands,
  slashWord,
  type SlashCommand,
} from "./views";

/** An agent that the person can tag with "@" (TASK-276.2). */
export interface Tag {
  id: string;
  /** Checked text of one line. */
  name: string;
}

/** The "@word" that ends at the caret, and the names that match it. */
function openTag(text: string, caret: number, tags: readonly Tag[]) {
  const word = /(?:^|[\s(])@([^\n@]{0,80})$/.exec(text.slice(0, caret))?.[1];
  if (word === undefined) return null;
  const typed = word.toLowerCase();
  const found = tags.filter(({ name }) => {
    const full = name.toLowerCase();
    return full.startsWith(typed) || full.includes(` ${typed}`);
  });
  return { at: caret - word.length - 1, found };
}

/**
 * A touch device with no mouse or trackpad: a phone or a tablet with no
 * keyboard case.
 */
const TOUCH_QUERY = "(hover: none) and (pointer: coarse)";

/**
 * The sticky composer of the chat (TASK-161). A text that starts with "/"
 * opens the slash palette. A command never goes to the agent. `tools`
 * holds the model chip. The Stop button of a running turn is in its
 * working bar, not here. `disabled` (the agent is off) blocks Send but not the commands, so that
 * the operator can type /enable.
 *
 * Keys (TASK-183): Enter sends. Shift+Enter or Alt+Enter starts a new line. Enter
 * while an input method (IME) composes a word never sends. On a touch
 * device with no mouse, Enter starts a new line and the Send button
 * sends, as in common phone chat apps: the on-screen keyboard has no
 * Shift+Enter. Ctrl+Enter (Cmd+Enter) sends everywhere.
 *
 * With `tags`, a "@" opens a list of their names (TASK-276.2).
 */
export function ChatComposer({
  boxRef,
  text,
  setText,
  commands,
  disabled,
  agentLoading = false,
  pending,
  error,
  onSubmit,
  onCommand,
  tags = [],
  onTag,
  above,
  tools,
  gauge,
  placeholder,
  help = {
    keys: NOTES.chatComposer,
    touch: NOTES.chatComposerTouch,
  },
}: {
  boxRef: RefObject<HTMLTextAreaElement | null>;
  text: string;
  setText: (text: string) => void;
  /** The commands of the harness of the agent (TASK-210.22). Empty: the
   * composer has no palette. */
  commands: readonly SlashCommand[];
  disabled: boolean;
  /** True while the agent state loads: Send waits, with no busy mark. */
  agentLoading?: boolean;
  pending: boolean;
  error: Error | null;
  onSubmit: (e: SyntheticEvent) => void;
  onCommand: (command: SlashCommand) => void;
  tags?: readonly Tag[];
  /** The person picked a name of the list. The text has it already. */
  onTag?: (id: string) => void;
  /** The reply strip of a pin, at the top of the box. */
  above?: ReactNode;
  /** The model chip and, in reply mode, "Unpin after sending". */
  tools?: ReactNode;
  /** The context ring, at the end of the toolbar. */
  gauge?: ReactNode;
  placeholder?: string;
  /** What Enter does, for a screen reader: with a keyboard, and on a touch
   * device. */
  help?: { keys: string; touch: string };
}) {
  const listId = useId();
  const touch = useMediaQuery(TOUCH_QUERY);
  const [active, setActive] = useState(0);
  // A "/word" that names no command of this agent.
  const [unknown, setUnknown] = useState<string | null>(null);
  // A chat with no commands sends each text as it is (TASK-268.3).
  const commandOf = commands.length > 0 ? slashWord : () => null;
  const slash = /^\/\S*$/.test(text);
  const found = slash ? matchCommands(text, commands) : [];
  const [caret, setCaret] = useState(0);
  // The place of an "@" whose list the person closed.
  const [closedTag, setClosedTag] = useState<number | null>(null);
  const tag = openTag(text, caret, tags);
  const names = tag && tag.at !== closedTag ? tag.found : [];
  const count = found.length || names.length;
  const open = count > 0;
  const at = Math.min(active, Math.max(count - 1, 0));
  const optionId = (i: number) =>
    `${listId}-${found[i]?.name ?? names[i]?.id ?? ""}`;
  const blocked =
    (disabled && !commandOf(text)) || !text.trim() || pending || agentLoading;

  useLayoutEffect(() => {
    const box = boxRef.current;
    if (!box) return;
    box.style.height = "";
    if (box.scrollHeight > box.clientHeight)
      box.style.height = `${String(box.scrollHeight + 2)}px`;
  }, [boxRef, text]);

  const run = (command: SlashCommand) => {
    setText("");
    setActive(0);
    onCommand(command);
  };
  const pickTag = ({ id, name }: Tag) => {
    const box = boxRef.current;
    if (!box || !tag) return;
    const space = /^\s/.test(text.slice(caret)) ? "" : " ";
    box.setRangeText(`@${name}${space}`, tag.at, caret, "end");
    setText(box.value);
    setCaret(box.selectionEnd);
    setClosedTag(tag.at);
    setActive(0);
    onTag?.(id);
  };
  const pickActive = () => {
    const command = found[at];
    const name = names[at];
    if (command) run(command);
    else if (name) pickTag(name);
  };
  const submit = (e: SyntheticEvent) => {
    const exact = exactCommand(text, commands);
    if (exact) {
      e.preventDefault();
      run(exact);
      return;
    }
    if (found.length > 0) {
      e.preventDefault();
      pickActive();
      return;
    }
    const word = commandOf(text);
    if (word) {
      e.preventDefault();
      setUnknown(word);
      return;
    }
    onSubmit(e);
  };

  return (
    <form className="composer" onSubmit={submit}>
      <ErrorMessage error={error} />
      {unknown ? (
        <p className="error" role="alert">
          No command /{unknown}. Type / to see the commands.
        </p>
      ) : null}
      {names.length > 0 ? (
        <ul
          className="slash-palette"
          id={listId}
          role="listbox"
          aria-label={ROOMS_TEXT.tagList}
        >
          {names.map((name, i) => (
            <li key={name.id} role="presentation">
              <button
                type="button"
                role="option"
                id={optionId(i)}
                aria-selected={i === at}
                className="slash-item"
                tabIndex={-1}
                onMouseDown={(e) => {
                  e.preventDefault();
                }}
                onClick={() => {
                  pickTag(name);
                }}
              >
                <span className="tag-name">{name.name}</span>
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      {found.length > 0 ? (
        <ul
          className="slash-palette"
          id={listId}
          role="listbox"
          aria-label="Commands"
        >
          {found.map((c, i) => {
            const head =
              c.group && (i === 0 || found[i - 1]?.group !== c.group);
            return (
              <li key={c.name} role="presentation">
                {head ? (
                  <div className="slash-group" aria-hidden="true">
                    {c.group}
                  </div>
                ) : null}
                <button
                  type="button"
                  role="option"
                  id={optionId(i)}
                  aria-selected={i === at}
                  className="slash-item"
                  tabIndex={-1}
                  onMouseDown={(e) => {
                    e.preventDefault();
                  }}
                  onClick={() => {
                    run(c);
                  }}
                >
                  <span className="slash-name">/{c.name}</span>
                  <span className="meta">{c.help}</span>
                  {c.view ? null : (
                    <span className="slash-kind meta">action</span>
                  )}
                </button>
              </li>
            );
          })}
        </ul>
      ) : null}
      <div className="composer-box">
        {above}
        <label htmlFor="chat-text" className="visually-hidden">
          Message
        </label>
        <textarea
          ref={boxRef}
          id="chat-text"
          rows={1}
          value={text}
          maxLength={8000}
          placeholder={
            disabled
              ? "The agent is off. Type /enable to turn it on."
              : (placeholder ?? "Message the agent, or type / for commands")
          }
          aria-describedby="chat-text-help"
          role={open ? "combobox" : undefined}
          aria-expanded={open ? true : undefined}
          aria-controls={open ? listId : undefined}
          aria-activedescendant={open ? optionId(at) : undefined}
          onSelect={(e) => {
            setCaret(e.currentTarget.selectionEnd);
          }}
          onChange={(e) => {
            const { value, selectionEnd } = e.target;
            setText(value);
            setCaret(selectionEnd);
            if (openTag(value, selectionEnd, tags)?.at !== closedTag)
              setClosedTag(null);
            setActive(0);
            setUnknown(null);
          }}
          onKeyDown={(e) => {
            // An input method composes a word: its Enter picks the word.
            // Safari ends the composition before that keydown, so only
            // keyCode 229 tells.
            // eslint-disable-next-line @typescript-eslint/no-deprecated
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (open && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
              e.preventDefault();
              setActive(
                e.key === "ArrowDown"
                  ? (at + 1) % count
                  : (at - 1 + count) % count,
              );
              return;
            }
            // Alt+Enter starts a new line, as Shift+Enter does.
            const newLine = e.shiftKey || e.altKey;
            if (open && (e.key === "Enter" || e.key === "Tab") && !newLine) {
              e.preventDefault();
              pickActive();
              return;
            }
            if (open && e.key === "Escape") {
              e.preventDefault();
              if (tag) setClosedTag(tag.at);
              else setText("");
              return;
            }
            if (e.key !== "Enter") return;
            const send = e.ctrlKey || e.metaKey || (!newLine && !touch);
            if (!send) {
              // A browser adds no new line for Alt+Enter: add it here.
              if (e.altKey && !e.shiftKey) {
                e.preventDefault();
                const box = e.currentTarget;
                box.setRangeText(
                  "\n",
                  box.selectionStart,
                  box.selectionEnd,
                  "end",
                );
                setText(box.value);
                setUnknown(null);
              }
              return;
            }
            e.preventDefault();
            if (!blocked) submit(e);
          }}
        />
        <div className="composer-row">
          {commands.length > 0 ? (
            <button
              type="button"
              className="ghost icon-only composer-slash"
              aria-label="Commands"
              title="Commands"
              onClick={() => {
                setText("/");
                setActive(0);
                setUnknown(null);
                boxRef.current?.focus();
              }}
            >
              /
            </button>
          ) : null}
          {tools}
          <span className="spacer" />
          {gauge}
          <button
            type="submit"
            className="primary composer-send"
            aria-label="Send"
            title={touch ? "Send" : "Send (Enter)"}
            disabled={blocked}
            aria-busy={pending}
          >
            <Icon name="send" size={16} />
          </button>
        </div>
      </div>
      <small className="visually-hidden" id="chat-text-help">
        {touch ? help.touch : help.keys}
      </small>
    </form>
  );
}
