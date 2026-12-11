/** TASK-210.29: the skills panel of a machine agent. */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { keys } from "../../api/queries";
import type {
  Agent,
  FoundSkill,
  Skill,
  SkillPreview,
  SkillRef,
} from "../../api/types";
import { AGENT_SKILLS, SKILL_FINDER } from "../../help";
import { AGENT_ID, fakeApi, makeAgent } from "../../test/fakeApi";
import { renderApp } from "../../test/render";
import { MAX_SKILLS, clearSkillChanges, putBack } from "./agentSkills";

const BASE = `/api/agents/${AGENT_ID}`;
const REPO = "https://github.com/example/skills";
Element.prototype.scrollIntoView = () => undefined;

const skill = (name: string, change: Partial<Skill> = {}): Skill => ({
  id: name.padEnd(32, "0"),
  name,
  owner_agent_id: null,
  shared: true,
  source: { kind: "git", url: REPO, ref: "HEAD", path: name, pin: "c" },
  promoted_from: null,
  version: 2,
  description: `About ${name}.`,
  size: 100,
  sha256: "d",
  created_at: "2026-12-10T10:00:00+00:00",
  updated_at: "2026-12-10T10:00:00+00:00",
  ...change,
});

const found = (name: string, change: Partial<FoundSkill> = {}): FoundSkill => ({
  name,
  description: `About ${name}.`,
  source: "github",
  state: "available",
  skill_id: null,
  url: REPO,
  ref: "HEAD",
  path: name,
  ...change,
});

const PREVIEW = {
  name: "charts",
  text: "TEXT",
  files: [],
  file_text: {},
  size: 10,
  sha256: "e",
  skipped: [],
  source: skill("charts").source,
  commit_link: false,
  model_invocable: true,
  warnings: [],
} as unknown as SkillPreview;

const ref = (name: string, change: Partial<SkillRef> = {}): SkillRef => ({
  name,
  version: null,
  ...change,
});
const OFF = { version: 1, enabled: false };

interface Reply {
  status: number;
  body: unknown;
}
const ok = (body: unknown): Reply => ({ status: 200, body });
const fault = (status: number, code: string): Reply => ({
  status,
  body: { error: { code, message: `fault ${code}` } },
});

function app({
  refs = [],
  library = ["notes", "charts", "plans"].map((n) => skill(n)),
  results = [],
  install,
}: {
  refs?: SkillRef[];
  library?: Skill[];
  results?: FoundSkill[];
  install?: Reply;
} = {}) {
  const made = makeAgent();
  const now: { agent: Agent; refuse: Reply[] } = {
    agent: {
      ...made,
      definition: { ...made.definition, kind: "machine", skills: refs },
    },
    refuse: [],
  };
  /** A save of another tab. */
  const elsewhere = (skills: SkillRef[]) => {
    now.agent = {
      ...now.agent,
      version: now.agent.version + 1,
      definition: { ...now.agent.definition, skills },
    };
  };
  const { calls } = fakeApi((call) => {
    const path = call.path.split("?")[0] ?? "";
    if (call.method === "PUT" && path === BASE) {
      const refused = now.refuse.shift();
      if (refused) return refused;
      const body = call.body as {
        definition: Agent["definition"];
        base_version: number;
      };
      if (body.base_version !== now.agent.version)
        return fault(409, "version_conflict");
      elsewhere(body.definition.skills);
      return ok(now.agent);
    }
    if (path === "/api/skills/import")
      return (call.body as { dry_run?: boolean }).dry_run
        ? ok(PREVIEW)
        : (install ?? {
            status: 201,
            body: { skill: skill("charts"), changed: true, skipped: [] },
          });
    switch (path) {
      case BASE:
        return ok(now.agent);
      case "/api/skills":
        return ok({ skills: library });
      case "/api/skills/find":
        return ok({ results, notice: null });
      case `${BASE}/machine/chat`:
        return ok({ agent_id: AGENT_ID, next_cursor: null, entries: [] });
      case `${BASE}/machine/requests`:
        return ok({ requests: [] });
      case `${BASE}/machine/problems`:
        return ok({ problems: [], waiting: 0 });
      case `${BASE}/machine/options`:
        return ok({ options: [], version: 0 });
      case `${BASE}/pins`:
        return ok({ agent_id: AGENT_ID, pins: [] });
      default:
        return undefined;
    }
  });
  const puts = () => calls.filter((c) => c.method === "PUT");
  const skills = () => now.agent.definition.skills;
  return { calls, now, elsewhere, puts, skills };
}

async function open() {
  const result = renderApp(`/agents/${AGENT_ID}/chat?view=skills`);
  const dialog = await screen.findByRole("dialog", { name: "Skills" });
  const panel = within(dialog);
  await panel.findByRole("heading", { name: AGENT_SKILLS.title });
  return { ...result, panel };
}
type Panel = Awaited<ReturnType<typeof open>>["panel"];

const names = (panel: Panel) =>
  within(panel.getByRole("list", { name: AGENT_SKILLS.title }))
    .getAllByRole("listitem")
    .map((row) => row.dataset.row);
const toggle = (panel: Panel, name: string) =>
  panel.findByRole("switch", { name: `${name} on` });
const bin = (panel: Panel, name: string) =>
  panel.findByRole("button", { name: `Remove ${name}` });
const undo = (panel: Panel, name: string) =>
  panel.findByRole("button", { name: `Undo: put ${name} back` });

async function search(panel: Panel) {
  await userEvent.type(
    await panel.findByRole("searchbox", { name: SKILL_FINDER.label }),
    "charts",
  );
  await userEvent.click(
    panel.getByRole("button", { name: SKILL_FINDER.addSkill }),
  );
  return within(await panel.findByRole("list", { name: "Skills found" }));
}

beforeEach(clearSkillChanges);
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the rows of /skills (TASK-210.29)", () => {
  it("shows the source, the state and a skill that the library lost", async () => {
    app({
      refs: [
        ref("notes"),
        ref("plans", { enabled: false }),
        ref("charts", { version: 9 }),
        ref("gone"),
      ],
      library: [
        skill("notes", {
          description: "Draw ‮it. <img src=x>",
          source: {
            kind: "operator",
            url: null,
            ref: null,
            path: null,
            pin: null,
          },
        }),
        skill("plans"),
        skill("charts"),
      ],
    });
    const { panel } = await open();
    const row = async (name: string) =>
      (await toggle(panel, name)).closest("li") as HTMLElement;
    await within(await row("notes")).findByText("Own");
    // The text of a stranger: plain, with its hidden characters.
    expect(await row("notes")).toHaveTextContent(
      "Draw ⟨U+202E⟩it. <img src=x>",
    );
    expect(await row("plans")).toHaveTextContent("GitHub");
    expect(await toggle(panel, "plans")).not.toBeChecked();
    expect(await toggle(panel, "gone")).toBeChecked();
    expect(await row("gone")).toHaveTextContent(AGENT_SKILLS.missing);
    expect(await row("charts")).toHaveTextContent(AGENT_SKILLS.missingVersion);
  });

  it("says when the agent has no skill", async () => {
    app();
    const { panel } = await open();
    expect(panel.getByText(AGENT_SKILLS.none)).toBeVisible();
  });

  it("switches a skill off and on, and keeps its row and its version", async () => {
    const { skills, puts } = app({ refs: [ref("notes", { version: 1 })] });
    const { panel } = await open();
    const box = await toggle(panel, "notes");
    await userEvent.click(box);
    await waitFor(() => {
      expect(skills()).toEqual([ref("notes", OFF)]);
    });
    expect(box).not.toBeChecked();
    await waitFor(() => {
      expect(box.closest("li")).toHaveAttribute("aria-busy", "false");
    });
    await userEvent.click(box);
    await waitFor(() => {
      expect(skills()).toEqual([ref("notes", { version: 1, enabled: true })]);
    });
    expect(puts()).toHaveLength(2);
  });
});

describe("remove and Undo (TASK-210.29)", () => {
  it("puts a skill back with its state, at its place", async () => {
    const all = [ref("notes"), ref("charts", OFF), ref("plans")];
    const { skills, calls } = app({ refs: all });
    const { panel } = await open();
    await userEvent.click(await bin(panel, "charts"));
    const button = await undo(panel, "charts");
    expect(skills()).toEqual([ref("notes"), ref("plans")]);
    expect(names(panel)).toEqual(["notes", "plans"]);
    // A keyboard user is at the Undo, then at the row that came back.
    await waitFor(() => {
      expect(button).toHaveFocus();
    });
    await userEvent.click(button);
    await waitFor(() => {
      expect(names(panel)).toEqual(["notes", "charts", "plans"]);
    });
    expect(skills()).toEqual(all);
    expect(panel.queryByText(/^Removed/)).toBeNull();
    // The library keeps the skill.
    expect(calls.filter((c) => c.method === "DELETE")).toEqual([]);
  });

  it("keeps a change that came after the removal", async () => {
    const { skills, elsewhere } = app({
      refs: [ref("notes"), ref("charts"), ref("plans")],
    });
    const { panel } = await open();
    await userEvent.click(await bin(panel, "charts"));
    await undo(panel, "charts");
    await userEvent.click(await toggle(panel, "plans"));
    await waitFor(() => {
      expect(skills()[1]?.enabled).toBe(false);
    });
    // Another tab adds a skill, and this panel does not know it.
    elsewhere([...skills(), ref("late")]);
    await userEvent.click(await undo(panel, "charts"));
    await waitFor(() => {
      expect(skills()).toEqual([
        ref("notes"),
        ref("charts"),
        ref("plans", { enabled: false }),
        ref("late"),
      ]);
    });
  });

  it("undoes two removals, also after the panel closed", async () => {
    const all = [ref("notes"), ref("charts"), ref("plans")];
    const { skills } = app({ refs: all });
    const { panel, unmount } = await open();
    await userEvent.click(await bin(panel, "notes"));
    await undo(panel, "notes");
    await userEvent.click(await bin(panel, "charts"));
    await undo(panel, "charts");
    unmount();
    const again = (await open()).panel;
    await userEvent.click(await undo(again, "charts"));
    await userEvent.click(await undo(again, "notes"));
    await waitFor(() => {
      expect(skills()).toEqual(all);
    });
  });

  it("finds the place when the other skills changed", () => {
    const gone = { ref: ref("b"), before: ["x", "a"] };
    const order = (...list: string[]) =>
      putBack(
        list.map((n) => ref(n)),
        gone,
      ).map((r) => r.name);
    expect(order("x", "a", "c")).toEqual(["x", "a", "b", "c"]);
    expect(order("x", "c")).toEqual(["x", "b", "c"]);
    expect(order("c")).toEqual(["b", "c"]);
    const there = [ref("b", OFF)];
    expect(putBack(there, gone)).toBe(there);
  });
});

describe("two changes at the same time (TASK-210.29)", () => {
  it("keeps the change of another tab", async () => {
    const { skills, elsewhere, puts } = app({
      refs: [ref("notes"), ref("charts")],
    });
    const { panel } = await open();
    const box = await toggle(panel, "notes");
    elsewhere([ref("notes"), ref("charts", OFF), ref("plans")]);
    await userEvent.click(box);
    await waitFor(() => {
      expect(skills()).toEqual([
        ref("notes", { enabled: false }),
        ref("charts", OFF),
        ref("plans"),
      ]);
    });
    expect(puts()).toHaveLength(2); // the refused save and the good one
    expect(panel.queryByRole("alert")).toBeNull();
  });

  it("saves no version when another tab made the same change", async () => {
    const { now, elsewhere, puts } = app({ refs: [ref("notes")] });
    const { panel } = await open();
    const box = await bin(panel, "notes");
    elsewhere([]);
    const version = now.agent.version;
    await userEvent.click(box);
    expect(await panel.findByText(AGENT_SKILLS.none)).toBeVisible();
    expect(puts()).toHaveLength(1); // only the refused save
    expect(now.agent.version).toBe(version);
  });

  it("runs the changes of two rows one after the other", async () => {
    const { skills, puts } = app({ refs: [ref("notes"), ref("charts")] });
    const { panel } = await open();
    const first = await toggle(panel, "notes");
    const second = await toggle(panel, "charts");
    // Three clicks before React renders. The second one on a row is no step.
    first.click();
    first.click();
    second.click();
    await waitFor(() => {
      expect(skills().map((r) => r.enabled)).toEqual([false, false]);
    });
    expect(puts()).toHaveLength(2);
  });

  it("says which change failed, and tries it again", async () => {
    const { skills, now } = app({ refs: [ref("notes")] });
    now.refuse = [fault(500, "internal")];
    const { panel } = await open();
    await userEvent.click(await bin(panel, "notes"));
    expect(
      await panel.findByText(AGENT_SKILLS.noRemove("notes")),
    ).toBeVisible();
    expect(names(panel)).toEqual(["notes"]);
    expect(panel.queryByText(/^Removed/)).toBeNull();
    await userEvent.click(panel.getByRole("button", { name: "Try again" }));
    await undo(panel, "notes");
    expect(skills()).toEqual([]);
    expect(panel.queryByRole("alert")).toBeNull();
  });
});

describe("Add skill (TASK-210.29)", () => {
  const github = { results: [found("charts")], refs: [ref("notes")] };

  async function install(panel: Panel) {
    const list = await search(panel);
    await userEvent.click(list.getByRole("button", { name: "Install charts" }));
    const dialog = within(
      await screen.findByRole("dialog", { name: "Install charts" }),
    );
    await dialog.findByText("TEXT");
    await userEvent.click(
      dialog.getByRole("button", { name: SKILL_FINDER.installAndAdd }),
    );
    return dialog;
  }

  it("installs a skill after its preview and adds it to this agent", async () => {
    const { skills, calls } = app(github);
    const { panel } = await open();
    await install(panel);
    await waitFor(() => {
      expect(skills()).toEqual([ref("notes"), ref("charts")]);
    });
    expect(await toggle(panel, "charts")).toBeChecked();
    expect(
      calls.filter((c) => c.path === "/api/skills/import").map((c) => c.body),
    ).toEqual([
      expect.objectContaining({ dry_run: true }),
      expect.objectContaining({ commit: "c", sha256: "e" }),
    ]);
  });

  it("says that the install failed, and adds nothing", async () => {
    const { puts } = app({ ...github, install: fault(502, "fetch_failed") });
    const { panel } = await open();
    const dialog = await install(panel);
    expect(await dialog.findByText(SKILL_FINDER.notInstalled)).toBeVisible();
    expect(dialog.getByRole("alert")).toHaveTextContent("fault fetch_failed");
    expect(puts()).toEqual([]);
  });

  it("says that only the second step failed, and repeats only that", async () => {
    const { now, skills, calls } = app(github);
    now.refuse = [fault(500, "internal")];
    const { panel } = await open();
    await install(panel);
    expect(
      await panel.findByText(AGENT_SKILLS.onlyInstalled("charts")),
    ).toBeVisible();
    expect(skills()).toEqual([ref("notes")]);
    await userEvent.click(panel.getByRole("button", { name: "Try again" }));
    await waitFor(() => {
      expect(skills()).toEqual([ref("notes"), ref("charts")]);
    });
    const imports = calls.filter((c) => c.path === "/api/skills/import");
    expect(imports).toHaveLength(2); // the preview and one install
  });

  it("adds a skill of the library with no install", async () => {
    const { skills, calls } = app({
      refs: [ref("notes")],
      results: [
        found("charts", { state: "installed", skill_id: "1" }),
        found("notes", { state: "installed", skill_id: "2" }),
        found("shipped", { source: "library", state: "installed", url: null }),
        found("plans", { state: "name_taken", skill_id: "3" }),
      ],
    });
    const { panel } = await open();
    const list = await search(panel);
    const rows = list.getAllByRole("listitem");
    expect(rows[1]).toHaveTextContent(SKILL_FINDER.added);
    expect(rows[2]).toHaveTextContent(SKILL_FINDER.codeAgentsOnly);
    expect(rows[3]).toHaveTextContent(SKILL_FINDER.nameTaken);
    expect(list.getAllByRole("button")).toHaveLength(1);
    await userEvent.click(list.getByRole("button", { name: "Add charts" }));
    await waitFor(() => {
      expect(skills()).toEqual([ref("notes"), ref("charts")]);
    });
    await waitFor(() => {
      expect(rows[0]).toHaveTextContent(SKILL_FINDER.added);
    });
    expect(calls.some((c) => c.path === "/api/skills/import")).toBe(false);
  });

  it("adds no skill above the limit", async () => {
    const refs = Array.from({ length: MAX_SKILLS }, (_, i) =>
      ref(`s${String(i)}`),
    );
    const { puts } = app({
      refs,
      results: [found("charts", { state: "installed", skill_id: "1" })],
    });
    const { panel } = await open();
    const list = await search(panel);
    await userEvent.click(list.getByRole("button", { name: "Add charts" }));
    expect(await panel.findByText(AGENT_SKILLS.noAdd("charts"))).toBeVisible();
    expect(panel.getByRole("alert")).toHaveTextContent(
      AGENT_SKILLS.full(MAX_SKILLS),
    );
    expect(puts()).toEqual([]);
  });

  it("takes the focus to an empty search box", async () => {
    app();
    const { panel } = await open();
    await userEvent.click(
      panel.getByRole("button", { name: SKILL_FINDER.addSkill }),
    );
    expect(
      panel.getByRole("searchbox", { name: SKILL_FINDER.label }),
    ).toHaveFocus();
  });

  it("shows a change of another place without a reload", async () => {
    const { elsewhere } = app({ refs: [ref("notes")] });
    const { panel, queryClient } = await open();
    elsewhere([ref("notes"), ref("plans")]);
    await queryClient.invalidateQueries({ queryKey: keys.agents });
    expect(await toggle(panel, "plans")).toBeChecked();
  });
});
