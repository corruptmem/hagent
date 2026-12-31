import { render, screen, waitFor } from "@testing-library/react";
import { expect, it } from "vitest";

// The set-up prints no DOM for a try of a waitFor. A failure must still show it.
it("shows the DOM one time when a findBy gives up", async () => {
  render(<p>the page</p>);
  const error = await screen
    .findByText("absent", {}, { timeout: 50 })
    .catch((e: unknown) => e as Error);
  expect((error as Error).message.match(/<p>/g)).toHaveLength(1);
});

it("prints no DOM for a try, and the DOM for a getBy outside of it", async () => {
  render(<p>the page</p>);
  let tried = "";
  await waitFor(() => {
    try {
      screen.getByText("absent");
    } catch (e) {
      tried = (e as Error).message;
    }
  });
  expect(tried).not.toContain("<p>");
  expect(() => screen.getByText("absent")).toThrow("<p>");
});
