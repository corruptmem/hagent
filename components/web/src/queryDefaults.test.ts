import { describe, expect, it } from "vitest";
import { ApiError } from "./api/client";
import { QUERY_DEFAULTS } from "./queryDefaults";

const retry = QUERY_DEFAULTS.queries?.retry;

function retries(failures: number, error: Error): boolean {
  if (typeof retry !== "function") throw new Error("no retry function");
  return retry(failures, error);
}

it("asks also with no network, so that the screen shows the failure", () => {
  expect(QUERY_DEFAULTS.queries?.networkMode).toBe("always");
  expect(QUERY_DEFAULTS.mutations?.networkMode).toBe("always");
});

describe("query retry (TASK-185)", () => {
  it("does not retry a client error", () => {
    expect(retries(0, new ApiError(404, "not_found", "gone"))).toBe(false);
    expect(retries(0, new ApiError(400, "bad", "bad"))).toBe(false);
  });

  it("retries a timeout, a rate limit, a server error and a network error 3 times", () => {
    for (const error of [
      new ApiError(408, "timeout", "slow"),
      new ApiError(429, "rate", "later"),
      new ApiError(502, "bad_gateway", "down"),
      new TypeError("Failed to fetch"),
    ]) {
      expect(retries(0, error)).toBe(true);
      expect(retries(2, error)).toBe(true);
      expect(retries(3, error)).toBe(false);
    }
  });
});
