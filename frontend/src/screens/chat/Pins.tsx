import { useContext, useState, type ReactNode } from "react";
import type { Pin } from "../../api/pins";
import type { ReplyRef } from "../../api/transcript";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Icon, StatusChip } from "../../components/ui";
import { PIN_TEXT } from "../../help";
import { ago, when } from "../inspect/format";
import {
  messageAnchor,
  PinContext,
  type PinContextValue,
  type ReplyTarget,
} from "./pinInfo";

// The pins in the chat of a code agent (TASK-158): the pinned bar, the pin
// mark of a pinned message with its actions, and the quote of a reply.

export function PinProvider({
  value,
  children,
}: {
  value: PinContextValue;
  children: ReactNode;
}) {
  return <PinContext.Provider value={value}>{children}</PinContext.Provider>;
}

/** Scroll to a chat message. False when the chat does not show it. */
function jump(messageId: string): boolean {
  const el = document.getElementById(messageAnchor(messageId));
  if (!el) return false;
  el.scrollIntoView({ block: "center", behavior: "smooth" });
  el.classList.add("pin-flash");
  setTimeout(() => {
    el.classList.remove("pin-flash");
  }, 1500);
  return true;
}

// The most characters of the message text in the pinned bar before "Show
// all".
const BAR_QUOTE_CHARS = 200;

/** Reply, Reply and unpin, and Unpin. */
function PinActions({ pin }: { pin: Pin }) {
  const ctx = useContext(PinContext);
  if (!ctx) return null;
  return (
    <span className="pin-actions">
      <button
        type="button"
        className="small"
        aria-label={PIN_TEXT.action(PIN_TEXT.reply, pin.title)}
        onClick={() => {
          ctx.reply({ pin, unpin: false });
        }}
      >
        {PIN_TEXT.reply}
      </button>
      <button
        type="button"
        className="small"
        aria-label={PIN_TEXT.action(PIN_TEXT.replyUnpin, pin.title)}
        onClick={() => {
          ctx.reply({ pin, unpin: true });
        }}
      >
        {PIN_TEXT.replyUnpin}
      </button>
      <button
        type="button"
        className="small"
        aria-label={PIN_TEXT.action(PIN_TEXT.unpin, pin.title)}
        onClick={() => {
          ctx.unpin(pin);
        }}
      >
        {PIN_TEXT.unpin}
      </button>
    </span>
  );
}

function replies(count: number): string {
  return count === 1 ? "1 reply" : `${String(count)} replies`;
}

/** The message text of a pin in the pinned bar, cut when it is long. */
function BarQuote({ text }: { text: string }) {
  const [all, setAll] = useState(false);
  const long = text.length > BAR_QUOTE_CHARS;
  const shown = long && !all ? `${text.slice(0, BAR_QUOTE_CHARS - 1)}…` : text;
  return (
    <div className="pin-bar-quote">
      <span>{shown}</span>
      {long ? (
        <button
          type="button"
          className="link"
          aria-expanded={all}
          onClick={() => {
            setAll(!all);
          }}
        >
          {all ? PIN_TEXT.less : PIN_TEXT.more}
        </button>
      ) : null}
    </div>
  );
}

/** One open pin in the pinned bar. */
function BarPin({ pin }: { pin: Pin }) {
  const [missing, setMissing] = useState(false);
  const text = pin.message?.text ?? "";
  return (
    <li>
      <Icon name="pin" size={14} />
      <button
        type="button"
        className="link pin-title"
        title={PIN_TEXT.jump}
        onClick={() => {
          setMissing(!jump(pin.message_id));
        }}
      >
        {pin.title}
      </button>
      <span className="muted" title={when(pin.pinned_at)}>
        {ago(pin.pinned_at)}
      </span>
      {pin.reply_count > 0 ? (
        <span className="muted">{replies(pin.reply_count)}</span>
      ) : null}
      <PinActions pin={pin} />
      {text ? <BarQuote text={text} /> : null}
      {missing ? (
        <p className="muted pin-missing" aria-live="polite">
          {text ? PIN_TEXT.notLoaded : PIN_TEXT.notShown}
        </p>
      ) : null}
    </li>
  );
}

/**
 * The open pins of the agent above the chat: the title, the age, the
 * reply count and the message text. The title scrolls to the pinned
 * message when the chat shows it.
 */
export function PinnedBar({ pins, error }: { pins: Pin[]; error: unknown }) {
  if (error) return <ErrorMessage error={error} />;
  if (pins.length === 0) return null;
  return (
    <section className="pinned-bar" aria-label={PIN_TEXT.bar}>
      <ul>
        {pins.map((pin) => (
          <BarPin key={pin.id} pin={pin} />
        ))}
      </ul>
    </section>
  );
}

/** The anchor of one chat message of the agent, with its pin mark. */
export function PinnedMessage({
  messageId,
  children,
}: {
  messageId: string | null | undefined;
  children: ReactNode;
}) {
  const ctx = useContext(PinContext);
  const pin = messageId ? ctx?.byMessage.get(messageId) : undefined;
  return (
    <div
      id={messageId ? messageAnchor(messageId) : undefined}
      className={pin ? "pinned-message" : undefined}
    >
      {pin ? (
        <p className="chat-meta pin-mark">
          <StatusChip tone="warning">{PIN_TEXT.pinned}</StatusChip>
          <strong>{pin.title}</strong>
          {pin.reply_count > 0 ? (
            <span className="muted">{replies(pin.reply_count)}</span>
          ) : null}
          <PinActions pin={pin} />
        </p>
      ) : null}
      {children}
    </div>
  );
}

/** The quoted pin of a reply of the operator. */
export function ReplyQuote({ reply }: { reply: ReplyRef }) {
  const quote = reply.quote ?? "";
  return (
    <blockquote className="pin-quote">
      <button
        type="button"
        className="link"
        title={PIN_TEXT.jump}
        disabled={!reply.message_id}
        onClick={() => {
          if (reply.message_id) jump(reply.message_id);
        }}
      >
        {PIN_TEXT.replyTo(reply.title ?? "")}
      </button>
      {quote ? (
        <span className="muted">
          {quote.length > 200 ? `${quote.slice(0, 199)}…` : quote}
        </span>
      ) : null}
    </blockquote>
  );
}

/**
 * The reply strip in the composer while a reply to a pin is open
 * (TASK-161): the pin, "Unpin after sending" and Cancel.
 */
export function ReplyStrip({
  target,
  onToggleUnpin,
  onCancel,
}: {
  target: ReplyTarget;
  onToggleUnpin: () => void;
  onCancel: () => void;
}) {
  return (
    <div
      className="pin-reply-strip"
      role="group"
      aria-label={PIN_TEXT.replyMode}
    >
      <Icon name="reply" size={14} />
      <span className="pin-reply-what">
        {PIN_TEXT.replyingTo}{" "}
        <button
          type="button"
          className="link"
          title={PIN_TEXT.jump}
          onClick={() => {
            jump(target.pin.message_id);
          }}
        >
          {target.pin.title}
        </button>
      </span>
      <label className="pin-reply-unpin">
        <input
          type="checkbox"
          checked={target.unpin}
          onChange={onToggleUnpin}
        />
        {PIN_TEXT.unpinAfter}
      </label>
      <button
        type="button"
        className="ghost icon-only"
        aria-label={PIN_TEXT.cancel}
        onClick={onCancel}
      >
        <Icon name="cross" size={14} />
      </button>
    </div>
  );
}
