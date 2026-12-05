import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { TERMS } from "../help";
import { Explain, ExplainedHeader } from "./Explain";

describe("Explain", () => {
  it("opens with the keyboard, announces the text and closes on Escape", async () => {
    render(
      <p>
        Path <Explain term="invocation.path" />
      </p>,
    );
    const button = screen.getByRole("button", { name: "About Path" });
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByRole("status")).toBeEmptyDOMElement();

    await userEvent.tab();
    expect(button).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(button).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByRole("status")).toHaveTextContent(
      TERMS["invocation.path"].text,
    );

    await userEvent.keyboard("{Escape}");
    expect(button).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
    expect(button).toHaveFocus();
  });

  it("closes on a press outside", async () => {
    render(
      <div>
        <button type="button">Other</button>
        <Explain term="rule.trial_agreement" />
      </div>,
    );
    await userEvent.click(
      screen.getByRole("button", { name: "About Trial agreement" }),
    );
    expect(screen.getByRole("status")).not.toBeEmptyDOMElement();
    await userEvent.click(screen.getByRole("button", { name: "Other" }));
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });

  it("keeps the plain name of a column header", () => {
    render(
      <table>
        <thead>
          <tr>
            <ExplainedHeader label="Outcome" term="rollback.outcome" />
          </tr>
        </thead>
      </table>,
    );
    expect(
      screen.getByRole("columnheader", { name: "Outcome" }),
    ).toBeInTheDocument();
  });
});
