import { useContext, type ReactNode } from "react";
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

function jump(messageId: string) {
  const el = document.getElementById(messageAnchor(messageId));
  if (!el) return;
  el.scrollIntoView({ block: "center", behavior: "smooth" });
  el.classList.add("pin-flash");
  setTimeout(() => {
    el.classList.remove("pin-flash");
  }, 1500);
}

/** Reply, Reply and unpin, and Unpin. */
function PinActions({ pin }: { pin: Pin }) {
  const ctx = useContext(PinContext);
  if (!ctx) return null;
  return (
    <span className="pin-actions">
      <button
        type="button"
        className="small"
        onClick={() => {
          ctx.reply({ pin, unpin: false });
        }}
      >
        {PIN_TEXT.reply}
      </button>
      <button
        type="button"
        className="small"
        onClick={() => {
          ctx.reply({ pin, unpin: true });
        }}
      >
        {PIN_TEXT.replyUnpin}
      </button>
      <button
        type="button"
        className="small"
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

/**
 * The open pins of the agent above the chat: the title, the age and the
 * reply count. The title scrolls to the pinned message when the chat
 * shows it.
 */
export function PinnedBar({ pins, error }: { pins: Pin[]; error: unknown }) {
  if (error) return <ErrorMessage error={error} />;
  if (pins.length === 0) return null;
  return (
    <section className="pinned-bar" aria-label={PIN_TEXT.bar}>
      <ul>
        {pins.map((pin) => (
          <li key={pin.id}>
            <Icon name="pin" size={14} />
            <button
              type="button"
              className="link pin-title"
              title={PIN_TEXT.jump}
              onClick={() => {
                jump(pin.message_id);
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
          </li>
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

/** The reply strip above the composer while a reply to a pin is open. */
export function ReplyStrip({
  target,
  onCancel,
}: {
  target: ReplyTarget;
  onCancel: () => void;
}) {
  return (
    <div className="pin-reply-strip" role="status">
      <span>
        {target.unpin
          ? PIN_TEXT.replyingUnpin(target.pin.title)
          : PIN_TEXT.replying(target.pin.title)}
      </span>
      <button type="button" className="small" onClick={onCancel}>
        {PIN_TEXT.cancel}
      </button>
    </div>
  );
}
