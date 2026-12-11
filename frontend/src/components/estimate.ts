import { ApiError } from "../api/client";
import type { EmbeddingEstimate } from "../api/types";

/** The estimate of a refused change (TASK-231.6), or null when `error` is
 * another error. The app refuses a change that costs money until the
 * operator confirms it. */
export function estimateOf(error: unknown): EmbeddingEstimate | null {
  return error instanceof ApiError && error.code === "reindex_confirm_required"
    ? (error.details as EmbeddingEstimate)
    : null;
}
