import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TOAST_TIME, Toast } from "./Toast";

afterEach(() => {
  vi.useRealTimers();
});

describe("Toast", () => {
  it("announces a success message and closes after the toast time", () => {
    vi.useFakeTimers();
    const onClose = vi.fn();
    render(<Toast message="Saved" onClose={onClose} />);
    expect(screen.getByRole("status")).toHaveTextContent("Saved");
    act(() => {
      vi.advanceTimersByTime(TOAST_TIME);
    });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("keeps an error until the operator closes it", async () => {
    const onClose = vi.fn();
    render(<Toast message="Not saved" tone="error" onClose={onClose} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Not saved");
    await userEvent.click(
      screen.getByRole("button", { name: "Close the message" }),
    );
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("keeps an empty live region when there is no message", () => {
    render(<Toast message={null} onClose={() => undefined} />);
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });
});
