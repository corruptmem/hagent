/**
 * The ID of one message of the chat. The app takes a message with an ID once,
 * so a send again after a lost answer makes no second message.
 */
export function newSendId(): string {
  // `randomUUID` is only there on a secure page; this works on each page.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
}
