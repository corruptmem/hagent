import { ApiError } from "../api/client";
import type { ConfirmedEstimate, EmbeddingEstimate } from "../api/types";

/** The estimate of a refused change (TASK-231.6), or null when `error` is
 * another error. The app refuses a change that costs money until the
 * operator confirms it. It asks again when the cost went up (TASK-235). */
export function estimateOf(error: unknown): EmbeddingEstimate | null {
  return error instanceof ApiError && error.code === "reindex_confirm_required"
    ? (error.details as EmbeddingEstimate)
    : null;
}

/** The amount that the dialog showed, exact: the dialog rounds the cost. */
export function confirmedOf({
  texts,
  cost_usd,
}: EmbeddingEstimate): ConfirmedEstimate {
  return { texts, cost_usd };
}
