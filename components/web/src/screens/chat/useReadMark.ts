import { useEffect, useRef, useSyncExternalStore } from "react";
import { useLostContact } from "../../connection";

function subscribe(listener: () => void): () => void {
  document.addEventListener("visibilitychange", listener);
  return () => {
    document.removeEventListener("visibilitychange", listener);
  };
}

/**
 * Tell the app with `mark` what the person read. `readTo` belongs to the loaded
 * messages, so a message that comes later stays unread. `showing`: the end of
 * the conversation is on the screen.
 */
export function useReadMark(
  readTo: number | undefined,
  showing: boolean,
  mark: (to: number) => Promise<unknown>,
): void {
  const visible = useSyncExternalStore(
    subscribe,
    () => document.visibilityState === "visible",
  );
  // The contact is back: try again what failed.
  const contact = useLostContact() === null;
  const sent = useRef(0);
  const send = useRef(mark);
  useEffect(() => {
    send.current = mark;
  });
  const reads = showing && visible && contact;
  useEffect(() => {
    if (!reads || !readTo || readTo <= sent.current) return;
    sent.current = readTo;
    send.current(readTo).catch(() => {
      sent.current = 0;
    });
  }, [readTo, reads]);
}
