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
import { NOTES } from "../../help";
import {
  exactCommand,
  matchCommands,
  slashWord,
  type SlashCommand,
} from "./views";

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
  const open = found.length > 0;
  const at = Math.min(active, Math.max(found.length - 1, 0));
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
  const submit = (e: SyntheticEvent) => {
    const exact = exactCommand(text, commands);
    if (exact) {
      e.preventDefault();
      run(exact);
      return;
    }
    if (open) {
      e.preventDefault();
      const pick = found[at];
      if (pick) run(pick);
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
      {open ? (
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
                  id={`${listId}-${c.name}`}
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
          aria-activedescendant={
            open && found[at] ? `${listId}-${found[at].name}` : undefined
          }
          onChange={(e) => {
            setText(e.target.value);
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
              const n = found.length;
              setActive(
                e.key === "ArrowDown" ? (at + 1) % n : (at - 1 + n) % n,
              );
              return;
            }
            // Alt+Enter starts a new line, as Shift+Enter does.
            const newLine = e.shiftKey || e.altKey;
            if (open && (e.key === "Enter" || e.key === "Tab") && !newLine) {
              e.preventDefault();
              const pick = found[at];
              if (pick) run(pick);
              return;
            }
            if (open && e.key === "Escape") {
              e.preventDefault();
              setText("");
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
