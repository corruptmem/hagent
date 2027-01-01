import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { machineChatApi, type ChatPanel } from "../../api/machineChat";
import { FakeWebSocket } from "../../test/setup";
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
  for (const { value } of cases.badContext) {
    const form = structuredClone(cases.form);
    for (const part of form.createSurface.components) {
      if (part.action)
        Object.assign(part.action.event.context, { note: value });
    }
    expect(validatePanelPayload(form)).toBeNull();
  }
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
  expect(button).toHaveAttribute("aria-disabled", "true");
  const retry = await screen.findByRole("button", { name: "Retry" });
  rerender(
    <A2uiSurfaceRuntime {...props} panel={{ ...panel, data_revision: 3 }} />,
  );
  fireEvent.click(retry);
  await screen.findByText("Sent");
  expect(send.mock.calls[0]?.[2].data_revision).toBe(2);
  expect(send).toHaveBeenCalledTimes(2);
  expect(send.mock.calls[1]).toEqual(send.mock.calls[0]);
  expect(send.mock.calls[0]?.[2].action.context).toEqual({
    route: ["lake"],
    minutes: 40,
  });
  send.mockRestore();
});

it("shows only the accepted inputs when another person sends the panel", () => {
  const { rerender } = render(<A2uiSurfaceRuntime {...props} />);
  fireEvent.click(screen.getByRole("button", { name: "Lake" }));
  const submission = {
    user_id: "bob",
    user_name: "Bob",
    values: { route: ["park"] },
  };
  rerender(
    <A2uiSurfaceRuntime
      {...props}
      panel={{ ...panel, state: "sent", submission }}
    />,
  );
  const receipt = screen.getByRole("status");
  expect(receipt).toHaveTextContent("Bob");
  expect(receipt).toHaveTextContent("Park");
  expect(receipt).not.toHaveTextContent(/Lake|Minutes/);
  expect(screen.queryByRole("slider")).toBeNull();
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
  const link = screen.getByRole("button", { name: "Read" });
  link.focus();
  fireEvent.click(link);
  expect(screen.getByRole("region")).toHaveFocus();
  expect(open).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Open link" }));
  expect(open).toHaveBeenCalledWith(
    "https://example.org/",
    "_blank",
    "noopener,noreferrer",
  );
  expect(link).toHaveFocus();
  open.mockRestore();
});

it("shares one stream while visible and drops a withdrawn reading", async () => {
  const observers: IntersectionObserverCallback[] = [];
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor(callback: IntersectionObserverCallback) {
        observers.push(callback);
      }
      observe() {}
      disconnect() {}
    },
  );
  function visible(isIntersecting: boolean) {
    for (const observe of observers)
      observe(
        [{ isIntersecting } as IntersectionObserverEntry],
        {} as IntersectionObserver,
      );
  }
  render(
    <A2uiSurfaceRuntime {...props} panel={{ ...panel, a2ui: cases.live }} />,
  );
  expect(FakeWebSocket.instances).toHaveLength(0);
  await act(async () => {
    visible(true);
    await Promise.resolve();
  });
  expect(FakeWebSocket.instances).toHaveLength(1);
  const socket = FakeWebSocket.instances[0];
  if (!socket) throw new Error("Missing subscription");
  const refs = ["now", "day"].map((component) => ({
    message: props.messageId,
    revision: 1,
    component,
  }));
  const reading = { name: "Room", unit: "°C", state: "21.4" };
  act(() => {
    socket.emit({
      refs,
      values: [
        reading,
        {
          ...reading,
          end: 86400000,
          zone: "Unknown/Zone",
          points: [
            [0, 21.4],
            [3600000, null],
            [7200000, 20],
            [80000000, 25],
          ],
        },
      ],
    });
  });
  const chart = screen.getByRole("slider");
  const lines = chart.querySelectorAll(".a2ui-chart-line");
  expect(lines).toHaveLength(2);
  expect(lines[0]?.getAttribute("d")).toMatch(/^M[^H]+H[\d.]+$/);
  expect(lines[1]?.getAttribute("d")).toMatch(/H[\d.]+V[\d.]+H[\d.]+$/);
  act(() => {
    socket.emit({
      refs: refs.slice(0, 1),
      values: [{ ...reading, state: "22" }],
    });
  });
  expect(screen.getByRole("table")).toHaveTextContent("21.4");
  expect(screen.getByText(/22 °C/)).toBeInTheDocument();
  act(() => {
    socket.emit({ refs, values: [null, null] });
  });
  expect(screen.queryByText(/21.4/)).toBeNull();
  await act(async () => {
    visible(false);
    await Promise.resolve();
  });
  expect(socket.onclose).toBeNull();
});
