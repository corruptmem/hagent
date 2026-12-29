import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ApiError } from "../api/client";
import type { ValidationIssue } from "../api/types";
import { ErrorMessage } from "./ErrorMessage";

function invalid(details: unknown): ApiError {
  return new ApiError(
    422,
    "definition_invalid",
    "the agent definition is not valid",
    details,
  );
}

// The issues below are the output of the Python validators of the app.

const MEMORY_LIMIT: ValidationIssue = {
  loc: ["machine", "limits", "memory_mib"],
  msg: "the memory is at most 1024 MiB (machine settings)",
  type: "limit_above_setting",
  ctx: { value: 4096, limit: 1024, kind: "machine" },
};

const CPU_LIMIT: ValidationIssue = {
  loc: ["machine", "limits", "cpus"],
  msg: "the CPU time is at most 1 CPUs (machine settings)",
  type: "limit_above_setting",
  ctx: { value: 2, limit: 1, kind: "machine" },
};

const DISK_LIMIT: ValidationIssue = {
  loc: ["machine", "limits", "disk_gib"],
  msg: "the disk is at most 10 GiB (machine settings)",
  type: "limit_above_setting",
  ctx: { value: 50, limit: 10, kind: "machine" },
};

const BUDGET_LIMIT: ValidationIssue = {
  loc: ["budget", "daily_usd"],
  msg: "the daily budget is at most 2.00 USD, the daily budget of all machine agents together (settings)",
  type: "limit_above_setting",
  ctx: { value: 5, limit: 2, kind: "machine" },
};

const MODEL_HOSTILE: ValidationIssue = {
  loc: ["budget", "daily_usd"],
  msg: 'the installation setting allowed_models does not allow openai/bad\u202e<img src=x onerror="alert(1)">',
  type: "model_not_allowed",
};

const UNKNOWN_KEY: ValidationIssue = {
  loc: ["budget", "daily_usd", "extra_key"],
  msg: "Extra inputs are not permitted",
  type: "extra_forbidden",
};

describe("ErrorMessage", () => {
  it.each([
    ["no details", undefined],
    ["an empty list", []],
  ])("shows the general error with %s", (_, details) => {
    render(<ErrorMessage error={invalid(details)} />);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(
      "the agent definition is not valid (definition_invalid)",
    );
    expect(within(alert).queryByRole("list")).toBeNull();
  });

  it("shows one issue with the label of its field and the limit", () => {
    render(<ErrorMessage error={invalid([MEMORY_LIMIT])} />);
    const alert = screen.getByRole("alert");
    const items = within(alert).getAllByRole("listitem");
    expect(items).toHaveLength(1);
    expect(items[0]).toHaveTextContent(
      "Memory (MiB): the memory is at most 1024 MiB (machine settings) The value is 4096; the limit is 1024.",
    );
    expect(alert.textContent).not.toContain("machine.limits.memory_mib");
  });

  it("shows several issues", () => {
    render(
      <ErrorMessage error={invalid([MEMORY_LIMIT, CPU_LIMIT, DISK_LIMIT])} />,
    );
    const alert = screen.getByRole("alert");
    const items = within(alert).getAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(items[0]).toHaveTextContent(
      "Memory (MiB): the memory is at most 1024 MiB (machine settings) The value is 4096; the limit is 1024.",
    );
    expect(items[1]).toHaveTextContent(
      "CPUs: the CPU time is at most 1 CPUs (machine settings) The value is 2; the limit is 1.",
    );
    expect(items[2]).toHaveTextContent(
      "Disk (GiB): the disk is at most 10 GiB (machine settings) The value is 50; the limit is 10.",
    );
  });

  it("shows the message of a limit issue with no ctx (an older app)", () => {
    const older: ValidationIssue = {
      loc: BUDGET_LIMIT.loc,
      msg: BUDGET_LIMIT.msg,
      type: BUDGET_LIMIT.type,
    };
    render(<ErrorMessage error={invalid([older])} />);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(BUDGET_LIMIT.msg);
    expect(alert.textContent).not.toContain("$5.00");
    expect(within(alert).queryByRole("link")).toBeNull();
  });

  it("keeps the part of a path that no label covers", () => {
    render(<ErrorMessage error={invalid([UNKNOWN_KEY])} />);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(
      "Daily budget, extra_key: Extra inputs are not permitted",
    );
    expect(alert.textContent).not.toContain("budget.daily_usd.extra_key");
  });

  const unknownPaths: [string[], string][] = [
    "constructor",
    "__proto__",
    "toString",
  ].flatMap((name) => [
    [[name], name],
    [["budget", "daily_usd", name], `Daily budget, ${name}`],
    [[name, "nested"], `${name}.nested`],
  ]);

  it.each(unknownPaths)(
    "looks up the label of %j by own properties only",
    (loc, expected) => {
      const issue: ValidationIssue = {
        loc,
        msg: "Extra inputs are not permitted",
        type: "extra_forbidden",
      };
      render(
        <ErrorMessage
          error={invalid([issue])}
          labels={{ "machine.limits.memory_mib": "Memory (MiB)" }}
        />,
      );
      const alert = screen.getByRole("alert");
      expect(alert).toHaveTextContent(
        `${expected}: Extra inputs are not permitted`,
      );
      expect(alert.textContent).not.toContain("function");
    },
  );

  it("shows the text of the API as plain text only", () => {
    const { container } = render(
      <ErrorMessage error={invalid([MODEL_HOSTILE])} />,
    );
    const alert = screen.getByRole("alert");
    expect(container.querySelector("img")).toBeNull();
    expect(alert.textContent).toContain('<img src=x onerror="alert(1)">');
    expect(alert.textContent).toContain("⟨U+202E⟩");
  });

  it("shows a long list of issues in one list", () => {
    const many = Array.from({ length: 40 }, (_, i) => {
      const id = i.toString(16).padStart(32, "0");
      return {
        loc: ["peers", "send_to", i],
        msg: `no agent with ID '${id}'`,
        type: "peer_not_found",
      };
    });
    render(<ErrorMessage error={invalid(many)} />);
    const items = within(screen.getByRole("alert")).getAllByRole("listitem");
    expect(items).toHaveLength(40);
    expect(items[39]).toHaveTextContent(
      "Peers that it may message: no agent with ID '00000000000000000000000000000027'",
    );
  });
});
