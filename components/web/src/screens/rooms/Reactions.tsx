/** The reactions of a message (TASK-276.2): the chips below it, and the picker. */
import {
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
  type RefObject,
} from "react";
import { Icon } from "../../components/ui";
import { ROOMS_TEXT } from "../../help";
import { COMMON_EMOJIS, emojiText, isEmoji, sameEmoji } from "./emoji";
import type { Reactions, Shown } from "./useReactions";

/** The chips: a tap adds the reaction of the person or removes it. */
export function ReactionChips({
  shown,
  toggle,
  busy,
}: Pick<Reactions, "shown" | "toggle" | "busy">) {
  if (shown.length === 0) return null;
  return (
    <ul
      className="room-reactions"
      aria-label={ROOMS_TEXT.reactions}
      aria-busy={busy}
    >
      {shown.map((r) => (
        <li key={r.emoji}>
          <button
            type="button"
            className="room-reaction"
            aria-pressed={r.own}
            aria-label={`${emojiText(r.emoji)} ${String(r.count)}: ${r.names}`}
            title={r.names}
            onClick={() => {
              toggle(r.emoji);
            }}
          >
            <span className="room-emoji">{emojiText(r.emoji)}</span>
            <span className="num">{r.count}</span>
          </button>
        </li>
      ))}
    </ul>
  );
}

/** The button that opens the picker, in the line with the name and the time. */
export function ReactButton({
  who,
  shown,
  toggle,
  button,
}: { who: string } & Pick<Reactions, "shown" | "toggle" | "button">) {
  const root = useRef<HTMLSpanElement>(null);
  const [open, setOpen] = useState(false);
  const id = useId();
  useEffect(() => {
    if (!open) return;
    const away = (e: Event) => {
      if (!root.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", away);
    document.addEventListener("focusin", away);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("focusin", away);
    };
  }, [open]);
  const close = () => {
    setOpen(false);
    button.current?.focus({ preventScroll: true });
  };
  return (
    <span className="room-react" ref={root}>
      <button
        ref={button}
        type="button"
        className="ghost icon-only room-react-button"
        aria-label={ROOMS_TEXT.react(who)}
        title={ROOMS_TEXT.react(who)}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={() => {
          setOpen(!open);
        }}
      >
        <Icon name="smile" size={16} />
      </button>
      {open ? (
        <Picker
          id={id}
          label={ROOMS_TEXT.react(who)}
          shown={shown}
          onPick={(emoji) => {
            close();
            toggle(emoji);
          }}
          onClose={close}
        />
      ) : null}
    </span>
  );
}

function Picker({
  id,
  label,
  shown,
  onPick,
  onClose,
}: {
  id: string;
  label: string;
  shown: Shown[];
  onPick: (emoji: string) => void;
  onClose: () => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  const [text, setText] = useState("");
  const [wrong, setWrong] = useState(false);
  useEffect(() => {
    const first = box.current?.querySelector("button");
    first?.focus({ preventScroll: true });
    // The last message is near the end of the list.
    box.current?.scrollIntoView({ block: "nearest" });
  }, []);
  return (
    <div
      ref={box}
      id={id}
      className="menu-popover room-picker"
      role="dialog"
      aria-label={label}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();
          onClose();
        } else {
          moveFocus(e, box);
        }
      }}
    >
      <div className="room-picker-grid">
        {COMMON_EMOJIS.map((emoji) => (
          <button
            key={emoji}
            type="button"
            className="ghost room-emoji"
            aria-label={ROOMS_TEXT.emoji(emoji)}
            aria-pressed={shown.some((r) => r.own && sameEmoji(r.emoji, emoji))}
            data-emoji
            onClick={() => {
              onPick(emoji);
            }}
          >
            {emoji}
          </button>
        ))}
      </div>
      <form
        className="room-picker-other"
        onSubmit={(e) => {
          e.preventDefault();
          const emoji = text.trim();
          if (isEmoji(emoji)) onPick(emoji);
          else setWrong(true);
        }}
      >
        <input
          type="text"
          value={text}
          aria-label={ROOMS_TEXT.otherEmoji}
          aria-invalid={wrong}
          aria-describedby={wrong ? `${id}-wrong` : undefined}
          placeholder={ROOMS_TEXT.otherEmoji}
          maxLength={40}
          autoComplete="off"
          onChange={(e) => {
            setText(e.target.value);
            setWrong(false);
          }}
        />
        <button type="submit" disabled={!text.trim()}>
          {ROOMS_TEXT.addEmoji}
        </button>
      </form>
      {wrong ? (
        <p className="error" role="alert" id={`${id}-wrong`}>
          {ROOMS_TEXT.notEmoji}
        </p>
      ) : null}
      {shown.length > 0 ? (
        // A phone shows no tooltip: the names are here too.
        <ul className="room-picker-who">
          {shown.map((r) => (
            <li key={r.emoji}>
              <span className="room-emoji">{emojiText(r.emoji)}</span> {r.names}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

/** The left and right arrow keys move between the emojis. */
function moveFocus(e: KeyboardEvent, box: RefObject<HTMLElement | null>) {
  if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
  const all = [
    ...(box.current?.querySelectorAll<HTMLElement>("[data-emoji]") ?? []),
  ];
  const at = all.indexOf(document.activeElement as HTMLElement);
  if (at < 0) return;
  e.preventDefault();
  const step = e.key === "ArrowRight" ? 1 : all.length - 1;
  all[(at + step) % all.length]?.focus();
}
