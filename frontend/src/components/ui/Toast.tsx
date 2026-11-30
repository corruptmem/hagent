import { useEffect, useRef } from "react";
import { Icon } from "./Icon";

export type ToastTone = "success" | "error" | "info";

/** The time in milliseconds before a success or info toast closes. */
export const TOAST_TIME = 5000;

/**
 * A short message about an action that is complete, at the bottom of the
 * window (TASK-73). A screen shows a toast for the result of its own
 * action, for example "Saved". A screen must not use a toast for the only
 * copy of an error: the error stays in the form as `ErrorMessage`.
 *
 * A success or info toast closes after `TOAST_TIME`. An error toast stays
 * until the operator closes it. The region is a live region, so a screen
 * reader announces the text.
 */
export function Toast({
  message,
  tone = "success",
  onClose,
}: {
  message: string | null;
  tone?: ToastTone;
  onClose: () => void;
}) {
  // The latest onClose, so that a new callback at each render does not
  // start the timer again.
  const close = useRef(onClose);
  useEffect(() => {
    close.current = onClose;
  }, [onClose]);

  useEffect(() => {
    if (message === null || tone === "error") return;
    const timer = window.setTimeout(() => {
      close.current();
    }, TOAST_TIME);
    return () => {
      window.clearTimeout(timer);
    };
  }, [message, tone]);

  return (
    <div
      className="toast-region"
      role={tone === "error" ? "alert" : "status"}
      aria-live={tone === "error" ? "assertive" : "polite"}
    >
      {message === null ? null : (
        <div className={`toast ${tone}`}>
          <Icon name={tone === "error" ? "cross" : "check"} />
          <span>{message}</span>
          <button
            type="button"
            className="link"
            aria-label="Close the message"
            onClick={onClose}
          >
            <Icon name="cross" size={14} />
          </button>
        </div>
      )}
    </div>
  );
}
