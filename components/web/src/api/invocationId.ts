/** The ID of an invocation: 32 hex characters. A row of the removed code
 * harness can have an ID of another form, which has no trace page. */
const INVOCATION_ID = /^[0-9a-f]{32}$/;

/** True when `value` has the form of an invocation ID. */
export function isInvocationId(value: unknown): value is string {
  return typeof value === "string" && INVOCATION_ID.test(value);
}
