import { act, fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { FoundSkill, SkillPreview, SkillSearch } from "../../api/types";
import { SKILL_FINDER } from "../../help";
import { fakeApi, type Call, type Handler } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { settingsBody } from "../../test/settings";

const URL = "https://github.com/example/demo-skills";
const COMMIT = "a".repeat(40);
const SHA = "b".repeat(64);
// A character that turns the text after it, and HTML and Markdown text.
const HOSTILE =
  "Draw ‮charts. <img src=x onerror=alert(1)> [link](https://example.org)";

const ok = (body: unknown) => ({ status: 200, body });

function row(change: Partial<FoundSkill> = {}): FoundSkill {
  return {
    name: "charts",
    description: HOSTILE,
    source: "github",
    state: "available",
    skill_id: null,
    url: URL,
    ref: "HEAD",
    path: "skills/charts",
    ...change,
  };
}

function preview(change: Partial<SkillPreview> = {}): SkillPreview {
  return {
    dry_run: true,
    name: "charts",
    description: HOSTILE,
    text: `---\nname: charts\n---\n${HOSTILE}`,
    files: ["run.sh"],
    file_text: { "run.sh": "FILE_TEXT" },
    size: 2048,
    sha256: SHA,
    skipped: ["link"],
    source: {
      kind: "git",
      url: URL,
      ref: "HEAD",
      path: "skills/charts",
      pin: COMMIT,
    },
    commit_link: false,
    model_invocable: true,
    warnings: [],
    changed: true,
    ...change,
  };
}

/** The fake API with the settings page and these routes. */
function pageApi(handler: Handler) {
  return fakeApi(
    (call) =>
      handler(call) ??
      (call.path === "/api/settings"
        ? ok(settingsBody({ defaults: { library_skills_default: [] } }))
        : undefined),
  );
}

function finderApi(
  search: SkillSearch,
  seen: SkillPreview = preview(),
  install = { status: 201, body: {} as unknown },
) {
  return pageApi((call: Call) => {
    if (call.path.startsWith("/api/skills/find")) return ok(search);
    if (call.path === "/api/skills/import")
      return (call.body as { dry_run?: boolean }).dry_run ? ok(seen) : install;
    return undefined;
  });
}

async function search(text: string) {
  renderApp("/settings/machine/skills");
  const box = await screen.findByRole("searchbox", { name: "Find a skill" });
  // The whole word in one step: the timer of the finder cannot run between
  // two keys on a slow host.
  box.focus();
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: "Enter" });
}
const imports = (calls: Call[]) =>
  calls.filter((c) => c.path === "/api/skills/import").map((c) => c.body);

describe("the skill finder", () => {
  it("shows the skill before Install, and installs what it showed", async () => {
    const { calls } = finderApi({ results: [row()], notice: null }, undefined, {
      status: 201,
      body: {
        skill: { name: "charts", id: "c".repeat(32) },
        changed: true,
        skipped: [],
      },
    });
    await search("charts");
    const list = await screen.findByRole("list", { name: "Skills found" });
    expect(
      within(list).getByText("github.com/example/demo-skills/skills/charts"),
    ).toBeInTheDocument();
    await userEvent.click(
      within(list).getByRole("button", { name: "Install charts" }),
    );
    const dialog = await screen.findByRole("dialog");
    expect(await within(dialog).findByText(COMMIT)).toBeInTheDocument();
    expect(within(dialog).getByText(/name: charts/)).toBeInTheDocument();
    expect(within(dialog).getByText(/link$/)).toBeInTheDocument();
    // A file shows when the operator opens it.
    await userEvent.click(within(dialog).getByText(/^run.sh/));
    expect(await within(dialog).findByText("FILE_TEXT")).toBeInTheDocument();
    const place = { kind: "github", url: URL, ref: "HEAD" };
    expect(imports(calls)).toEqual([
      { ...place, path: "skills/charts", dry_run: true },
    ]);
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Install" }),
    );
    expect(
      await screen.findByText(`charts ${SKILL_FINDER.installedDone}`),
    ).toBeVisible();
    expect(imports(calls)[1]).toEqual({
      ...place,
      path: "skills/charts",
      commit: COMMIT,
      sha256: SHA,
    });
    // The page loads the installed skills again.
    expect(
      calls.filter((c) => c.path === "/api/skills?owner=shared"),
    ).toHaveLength(2);
  });

  it("shows the text of a skill as plain text", async () => {
    finderApi(
      { results: [row()], notice: null },
      preview({
        commit_link: true,
        warnings: [{ file: "run.sh", threats: ["prompt_injection"] }],
      }),
    );
    await search("charts");
    const list = await screen.findByRole("list", { name: "Skills found" });
    expect(list).toHaveTextContent("Draw ⟨U+202E⟩charts. <img src=x");
    await userEvent.click(within(list).getByRole("button"));
    const dialog = await screen.findByRole("dialog");
    expect(
      await within(dialog).findByText(SKILL_FINDER.commitLink),
    ).toBeVisible();
    expect(
      within(dialog).getByText(`${SKILL_FINDER.warning} run.sh`),
    ).toBeVisible();
    expect(dialog).toHaveTextContent("⟨U+202E⟩charts. <img src=x");
    expect(dialog.querySelector("img, a")).toBeNull();
  });

  it("shows an error of the preview and blocks Install", async () => {
    pageApi((call) => {
      if (call.path.startsWith("/api/skills/find"))
        return ok({ results: [row()], notice: null });
      if (call.path === "/api/skills/import")
        return {
          status: 413,
          body: { error: { code: "too_large", message: "the skill is large" } },
        };
      return undefined;
    });
    await search("charts");
    await userEvent.click(
      await screen.findByRole("button", { name: "Install charts" }),
    );
    const dialog = await screen.findByRole("dialog");
    expect(
      await within(dialog).findByText(/the skill is large/),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByRole("button", { name: "Install" }),
    ).toBeDisabled();
  });

  it("sends one install for a double click, and shows its error below the text", async () => {
    const { calls } = finderApi({ results: [row()], notice: null }, undefined, {
      status: 409,
      body: { error: { code: "name_taken", message: "the name is taken" } },
    });
    await search("charts");
    const open = await screen.findByRole("button", { name: "Install charts" });
    await userEvent.click(open);
    const dialog = await screen.findByRole("dialog");
    const text = await within(dialog).findByText(/name: charts/);
    const button = within(dialog).getByRole("button", { name: "Install" });
    // Two clicks before React renders the button again.
    act(() => {
      button.click();
      button.click();
    });
    // The button keeps the focus, so that Escape reaches the dialog.
    expect(button).toBeEnabled();
    const error = await within(dialog).findByRole("alert");
    expect(error).toHaveTextContent("the name is taken");
    expect(imports(calls)).toHaveLength(2); // the preview and one install
    expect(
      text.compareDocumentPosition(error) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    // A new try works, and the focus goes back to the row.
    await userEvent.click(button);
    expect(imports(calls)).toHaveLength(3);
    await userEvent.keyboard("{Escape}");
    expect(open).toHaveFocus();
  });
});
