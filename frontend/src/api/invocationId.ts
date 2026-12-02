/**
 * The forms of an invocation ID (TASK-101), as in the trace route of the
 * app (`docs/api.md`, "Read an invocation trace"):
 *
 * - 32 hex characters: an invocation of the router.
 * - `code-<agent ID>-<turn ID>`: a conversation turn of a code agent.
 * - `code-<agent ID>-<turn ID>-cache`: a compaction run before the prompt
 *   cache expired.
 */
const INVOCATION_ID =
  /^(?:[0-9a-f]{32}|code-[0-9a-f]{32}-[0-9]{1,18}(?:-cache)?)$/;

/** True when `value` has one of the forms of an invocation ID. */
export function isInvocationId(value: unknown): value is string {
  return typeof value === "string" && INVOCATION_ID.test(value);
}
