import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { machineChatApi, type ChatPanel } from "../../api/machineChat";
import cases from "../../test/fixtures/panels.json";
import { A2uiSurfaceRuntime } from "./a2uiRuntime";
import { validatePanelPayload } from "./safety";

const panel: ChatPanel = {
  format: 1,
  revision: 1,
  data_revision: 1,
  state: "open",
  mode: "once",
  a2ui: cases.form,
};
const props = {
  agentId: "guide",
  agentName: "Guide",
  messageId: "post-1",
  enabled: true,
  panel,
};

it("refuses unsafe bindings, unknown components and updates before drawing", () => {
  const { createSurface: s } = cases.list;
  const valid = (components: unknown[]) =>
    validatePanelPayload({
      ...cases.list,
      createSurface: { ...s, components },
    });
  expect(valid(s.components)).not.toBeNull();
  for (const path of cases.badPaths)
    expect(
      valid([
        {
          id: "root",
          component: "List",
          children: { path, componentId: "line" },
        },
        s.components[1],
      ]),
    ).toBeNull();
  for (const name of cases.badCalls)
    expect(
      valid([
        {
          id: "root",
          component: "Text",
          text: { "@call": name, args: { value: "x" } },
        },
      ]),
    ).toBeNull();
  expect(
    valid([{ id: "root", component: "Image", url: "https://example.org" }]),
  ).toBeNull();
  expect(
    valid([
      {
        id: "root",
        component: "Link",
        label: "Notes",
        url: "https://a@b.example",
      },
    ]),
  ).toBeNull();
  expect(
    validatePanelPayload({ ...cases.list, updateDataModel: {} }),
  ).toBeNull();
});

it("keeps edits across a refresh and retries a lost answer with one key", async () => {
  const send = vi
    .spyOn(machineChatApi, "panelAction")
    .mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValue({ item_id: "inbox-1" });
  const { rerender } = render(<A2uiSurfaceRuntime {...props} />);
  fireEvent.click(screen.getByRole("button", { name: "Lake" }));
  fireEvent.change(screen.getByRole("slider"), { target: { value: "40" } });
  const s = cases.form.createSurface;
  const a2ui = {
    ...cases.form,
    createSurface: { ...s, dataModel: { ...s.dataModel, title: "Updated" } },
  };
  rerender(
    <A2uiSurfaceRuntime
      {...props}
      panel={{ ...panel, a2ui, data_revision: 2 }}
    />,
  );
  const button = screen.getByRole("button", { name: "Send choice" });
  fireEvent.click(button);
  expect(button).toBeDisabled();
  await screen.findByText(/Could not send/);
  fireEvent.click(button);
  await screen.findByText("Sent");
  expect(button).toBeDisabled();
  expect(send).toHaveBeenCalledTimes(2);
  expect(send.mock.calls[1]).toEqual(send.mock.calls[0]);
  expect(send.mock.calls[0]?.[2].action.context).toEqual({
    route: ["lake"],
    minutes: 40,
  });
  send.mockRestore();
});

it("treats text as inert and asks before opening a link", () => {
  const open = vi.spyOn(window, "open").mockReturnValue(null);
  const a2ui = {
    ...cases.form,
    createSurface: {
      ...cases.form.createSurface,
      components: [
        { id: "root", component: "Column", children: ["text", "link"] },
        {
          id: "text",
          component: "Text",
          text: "<script>bad()</script> ![x](https://example.org/image) /status",
        },
        {
          id: "link",
          component: "Link",
          label: "Read",
          url: "https://example.org/",
        },
      ],
    },
  };
  const { container } = render(
    <A2uiSurfaceRuntime {...props} panel={{ ...panel, a2ui }} />,
  );
  expect(container.querySelector("img,script,a")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Read" }));
  expect(open).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Open link" }));
  expect(open).toHaveBeenCalledWith(
    "https://example.org/",
    "_blank",
    "noopener,noreferrer",
  );
  open.mockRestore();
});
