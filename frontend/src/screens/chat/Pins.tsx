import { useContext, useState, type ReactNode } from "react";
import type { Pin } from "../../api/pins";
import type { ReplyRef } from "../../api/transcript";
import { ErrorMessage } from "../../components/ErrorMessage";
import { Icon } from "../../components/ui";
import { PIN_TEXT } from "../../help";
import { ago, clockTime, when } from "../inspect/format";
import {
  messageAnchor,
  PinContext,
  type PinContextValue,
  type ReplyTarget,
} from "./pinInfo";

// The pins in the chat of a code agent (TASK-158, TASK-161, design boards
// Refined-Chat and Refined-States): the pinned bar, the pinned message
// with its badge and actions, the reply line of a reply, and the reply
// strip and the "Unpin after sending" box of the composer.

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

function PinIcon({ size = 13 }: { size?: number }) {
  return (
    <span className="pin-icon" aria-hidden="true">
      <Icon name="pin" size={size} />
    </span>
  );
}

/**
 * The open pins of the agent above the chat: one pin at a time, with
 * "Waiting for you", its age, "1 of N", the title, Reply and Unpin. The
 * title scrolls to the pinned message when the chat shows it.
 */
export function PinnedBar({ pins, error }: { pins: Pin[]; error: unknown }) {
  const ctx = useContext(PinContext);
  const [at, setAt] = useState(0);
  const [missing, setMissing] = useState(false);
  if (error) return <ErrorMessage error={error} />;
  if (pins.length === 0) return null;
  const index = Math.min(at, pins.length - 1);
  const pin = pins[index];
  if (!pin) return null;
  const step = (by: number) => {
    setAt((index + by + pins.length) % pins.length);
    setMissing(false);
  };
  return (
    <section className="pinned-bar" aria-label={PIN_TEXT.bar}>
      <PinIcon />
      <div className="pinned-bar-main">
        <p className="pinned-bar-head">
          <strong>{PIN_TEXT.waitingForYou}</strong>
          <span className="meta">
            <span title={when(pin.pinned_at)}>{ago(pin.pinned_at)}</span>
            {" · "}
            {PIN_TEXT.ofCount(index + 1, pins.length)}
          </span>
          {pins.length > 1 ? (
            <span className="pinned-bar-step">
              <button
                type="button"
                className="ghost icon-only"
                aria-label={PIN_TEXT.previous}
                onClick={() => {
                  step(-1);
                }}
              >
                <Icon name="chevron" size={12} className="flip" />
              </button>
              <button
                type="button"
                className="ghost icon-only"
                aria-label={PIN_TEXT.next}
                onClick={() => {
                  step(1);
                }}
              >
                <Icon name="chevron" size={12} />
              </button>
            </span>
          ) : null}
        </p>
        <button
          type="button"
          className="pinned-bar-title"
          title={PIN_TEXT.jump}
          onClick={() => {
            setMissing(!jump(pin.message_id));
          }}
        >
          {pin.title}
        </button>
        {missing ? (
          <div className="pin-missing" aria-live="polite">
            <p className="meta">
              {pin.message?.text ? PIN_TEXT.notLoaded : PIN_TEXT.notShown}
            </p>
            {pin.message?.text ? <PinText text={pin.message.text} /> : null}
          </div>
        ) : null}
      </div>
      {ctx ? (
        <div className="pinned-bar-actions">
          <button
            type="button"
            className="ghost accent"
            aria-label={PIN_TEXT.action(PIN_TEXT.reply, pin.title)}
            onClick={() => {
              ctx.reply({ pin, unpin: true });
            }}
          >
            {PIN_TEXT.reply}
          </button>
          <button
            type="button"
            className="ghost icon-only"
            aria-label={PIN_TEXT.action(PIN_TEXT.unpin, pin.title)}
            title={PIN_TEXT.unpin}
            onClick={() => {
              ctx.unpin(pin);
            }}
          >
            <Icon name="cross" size={14} />
          </button>
        </div>
      ) : null}
    </section>
  );
}

/** The cut-off length of a pinned text that the chat does not show. */
const CUT = 200;

/** The text of a pin that the chat does not show, cut with "Show all". */
function PinText({ text }: { text: string }) {
  const [all, setAll] = useState(false);
  const long = text.length > CUT;
  return (
    <p className="pin-text">
      {all || !long ? text : `${text.slice(0, CUT)}…`}{" "}
      {long ? (
        <button
          type="button"
          className="link"
          onClick={() => {
            setAll(!all);
          }}
        >
          {all ? PIN_TEXT.less : PIN_TEXT.more}
        </button>
      ) : null}
    </p>
  );
}

/**
 * The anchor of one chat message of the agent. A pinned message has the
 * accent ring, the badge "Pinned · Waiting for you" with its title, and
 * Reply and Unpin under it with `foot` (the agent and the time).
 */
export function PinnedMessage({
  messageId,
  foot,
  children,
}: {
  messageId: string | null | undefined;
  foot?: ReactNode;
  children: ReactNode;
}) {
  const ctx = useContext(PinContext);
  const pin = messageId ? ctx?.byMessage.get(messageId) : undefined;
  if (!pin || !ctx)
    return (
      <div id={messageId ? messageAnchor(messageId) : undefined}>
        {children}
      </div>
    );
  return (
    <div
      id={messageId ? messageAnchor(messageId) : undefined}
      className="pinned-message"
    >
      <p className="pin-mark">
        <span className="pin-badge">
          <Icon name="pin" size={11} />
          {PIN_TEXT.pinnedWaiting}
        </span>
        <span className="meta">{pin.title}</span>
      </p>
      {children}
      <div className="pin-actions">
        <button
          type="button"
          className="ghost accent"
          aria-label={PIN_TEXT.action(PIN_TEXT.reply, pin.title)}
          onClick={() => {
            ctx.reply({ pin, unpin: true });
          }}
        >
          <Icon name="reply" size={14} />
          {PIN_TEXT.reply}
        </button>
        <button
          type="button"
          className="ghost"
          aria-label={PIN_TEXT.action(PIN_TEXT.unpin, pin.title)}
          onClick={() => {
            ctx.unpin(pin);
          }}
        >
          {PIN_TEXT.unpin}
        </button>
        <span className="spacer" />
        {foot}
      </div>
    </div>
  );
}

/**
 * The reply line above a reply of the operator: a curved connector,
 * "Reply to pin", and the pin with its title, author and time. It
 * scrolls to the pinned message.
 */
export function ReplyLine({
  reply,
  agentName,
}: {
  reply: ReplyRef;
  agentName: string;
}) {
  const by = reply.at ? `${agentName}, ${clockTime(reply.at)}` : agentName;
  return (
    <button
      type="button"
      className="reply-line"
      title={PIN_TEXT.jump}
      aria-label={PIN_TEXT.replyTo(reply.title ?? "")}
      disabled={!reply.message_id}
      onClick={() => {
        if (reply.message_id) jump(reply.message_id);
      }}
    >
      <svg
        className="reply-curve"
        width="22"
        height="14"
        viewBox="0 0 22 14"
        aria-hidden="true"
      >
        <path d="M21 13V7a5 5 0 0 0-5-5H1" />
      </svg>
      <span className="reply-what">
        <Icon name="reply" size={13} />
        {PIN_TEXT.replyLine}
      </span>
      <span className="reply-pin">
        <Icon name="pin" size={11} />
        <span className="reply-pin-text">
          <strong>{reply.title ?? ""}</strong>
          <span className="meta"> · {by}</span>
        </span>
      </span>
    </button>
  );
}

/**
 * The reply strip at the top of the composer while a reply to a pin is
 * open (TASK-161): "Replying to pin · <title>" and Cancel.
 */
export function ReplyStrip({
  target,
  onCancel,
}: {
  target: ReplyTarget;
  onCancel: () => void;
}) {
  return (
    <div
      className="pin-reply-strip"
      role="group"
      aria-label={PIN_TEXT.replyMode}
    >
      <Icon name="reply" size={14} />
      <button
        type="button"
        className="pin-reply-what"
        title={PIN_TEXT.jump}
        onClick={() => {
          jump(target.pin.message_id);
        }}
      >
        <strong>{PIN_TEXT.replyingTo}</strong>
        <span className="meta"> · {target.pin.title}</span>
      </button>
      <button
        type="button"
        className="ghost icon-only"
        aria-label={PIN_TEXT.cancel}
        onClick={onCancel}
      >
        <Icon name="cross" size={13} />
      </button>
    </div>
  );
}

/** "Unpin after sending" in the toolbar of the composer. */
export function UnpinAfter({
  checked,
  onToggle,
}: {
  checked: boolean;
  onToggle: () => void;
}) {
  return (
    <label className="pin-reply-unpin">
      <input type="checkbox" checked={checked} onChange={onToggle} />
      {PIN_TEXT.unpinAfter}
    </label>
  );
}
