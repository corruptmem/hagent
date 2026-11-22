import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { LazyDetails } from "./LazyDetails";

describe("LazyDetails", () => {
  it("renders the content only while the browser holds it open", async () => {
    render(
      <LazyDetails summary="Large result">
        {() => <p>the content</p>}
      </LazyDetails>,
    );
    expect(screen.queryByText("the content")).toBeNull();
    await userEvent.click(screen.getByText("Large result"));
    expect(await screen.findByText("the content")).toBeInTheDocument();
    await userEvent.click(screen.getByText("Large result"));
    await waitFor(() => {
      expect(screen.queryByText("the content")).toBeNull();
    });
  });

  it("follows an open that the browser makes, for example find in page", async () => {
    const { container } = render(
      <LazyDetails summary="Large result">
        {() => <p>the content</p>}
      </LazyDetails>,
    );
    const details = container.querySelector("details");
    if (!details) throw new Error("no details");
    details.open = true;
    expect(await screen.findByText("the content")).toBeInTheDocument();
  });
});
