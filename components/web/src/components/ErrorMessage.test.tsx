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

function issue(
  loc: ValidationIssue["loc"],
  msg: string,
  type = "value_error",
): ValidationIssue {
  return { loc, msg, type };
}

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
    render(
      <ErrorMessage
        error={invalid([
          issue(
            ["machine", "limits", "memory_mib"],
            "the memory is at most 1024 MiB (machine settings)",
            "limit_above_setting",
          ),
        ])}
      />,
    );
    const alert = screen.getByRole("alert");
    const items = within(alert).getAllByRole("listitem");
    expect(items).toHaveLength(1);
    expect(items[0]).toHaveTextContent(
      "Memory (MiB): the memory is at most 1024 MiB (machine settings)",
    );
    expect(alert.textContent).not.toContain("machine.limits.memory_mib");
  });

  it("shows several issues", () => {
    render(
      <ErrorMessage
        error={invalid([
          issue(
            ["machine", "limits", "cpus"],
            "the CPU time is at most 1 CPUs (machine settings)",
            "limit_above_setting",
          ),
          issue(
            ["models", "chat"],
            "the installation setting allowed_models does not allow vendor/model",
            "model_not_allowed",
          ),
          issue(
            ["tools", "ha", "read", "entities", 0],
            "light.hall is not in the HA read scope of Parent",
            "exceeds_parent",
          ),
        ])}
      />,
    );
    const alert = screen.getByRole("alert");
    const items = within(alert).getAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(items[0]).toHaveTextContent(
      "CPU time (CPUs): the CPU time is at most 1 CPUs (machine settings)",
    );
    expect(items[1]).toHaveTextContent(
      "Chat model: the installation setting allowed_models does not allow vendor/model",
    );
    expect(items[2]).toHaveTextContent(
      "Read: entities: light.hall is not in the HA read scope of Parent",
    );
  });

  it("shows the text of the API as plain text only", () => {
    const text = '<img src=x onerror="alert(1)"> and \u202e hidden';
    const { container } = render(
      <ErrorMessage error={invalid([issue(["instructions"], text)])} />,
    );
    const alert = screen.getByRole("alert");
    expect(container.querySelector("img")).toBeNull();
    expect(alert.textContent).toContain('<img src=x onerror="alert(1)">');
    expect(alert.textContent).toContain("⟨U+202E⟩ hidden");
  });

  it("shows a long list of issues in one list", () => {
    const many = Array.from({ length: 40 }, (_, i) =>
      issue(["peers", "send_to", i], `no agent with ID <${String(i)}>`),
    );
    render(<ErrorMessage error={invalid(many)} />);
    const items = within(screen.getByRole("alert")).getAllByRole("listitem");
    expect(items).toHaveLength(40);
    expect(items[39]).toHaveTextContent(
      "Peers that it may message: no agent with ID <39>",
    );
  });
});
