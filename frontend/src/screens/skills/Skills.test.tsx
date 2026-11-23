import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import type { FieldText } from "../../help";
import { SKILL_FIELDS } from "../../help";
import type { Skill, SkillDetail } from "../../api/types";
import { AGENT_ID, fakeApi, makeAgent, type Call } from "../../test/fakeApi";
import { renderApp } from "../../test/render";

const SHARED_ID = "e".repeat(32);
const AGENT_SKILL_ID = "f".repeat(32);
const NOW = "2026-11-23T10:00:00+00:00";
const TEXT =
  "---\nname: heating-guide\ndescription: Plan heating.\n---\nSteps.\n";

function makeSkill(change: Partial<Skill> = {}): Skill {
  return {
    id: SHARED_ID,
    name: "heating-guide",
    owner_agent_id: null,
    shared: true,
    source: {
      kind: "git",
      url: "https://git.example.org/team/skills.git",
      ref: "v1",
      path: "skills/heating-guide",
      pin: "a".repeat(40),
    },
    promoted_from: null,
    version: 2,
    description: "Plan heating.",
    size: 120,
    sha256: "b".repeat(64),
    created_at: NOW,
    updated_at: NOW,
    ...change,
  };
}

const AGENT_SKILL = makeSkill({
  id: AGENT_SKILL_ID,
  name: "notes",
  owner_agent_id: AGENT_ID,
  shared: false,
  source: { kind: "agent", url: null, ref: null, path: null, pin: null },
  version: 1,
  description: "Agent notes.",
});

function detail(skill: Skill): SkillDetail {
  const version = {
    version: skill.version,
    description: skill.description,
    sha256: skill.sha256,
    size: skill.size,
    author_agent_id: skill.owner_agent_id,
    source_pin: skill.source.pin,
    note: "",
    created_at: NOW,
    files: ["references/a.md"],
  };
  return {
    ...skill,
    current: {
      ...version,
      skill_id: skill.id,
      text: TEXT,
      file_text: { "references/a.md": "Extra text." },
      extra: {},
    },
    versions: [version, { ...version, version: 1, files: [] }],
  };
}

const ok = (body: unknown) => ({ status: 200, body });

function skillsApi() {
  return fakeApi((call: Call) => {
    const { method, path } = call;
    if (method === "GET" && path.startsWith("/api/skills?owner=shared"))
      return ok({ skills: [makeSkill()] });
    if (method === "GET" && path === "/api/skills")
      return ok({ skills: [makeSkill(), AGENT_SKILL] });
    if (method === "GET" && path === "/api/agents")
      return ok({ agents: [makeAgent()] });
    if (method === "POST" && path === "/api/skills/import") {
      const body = call.body as { dry_run?: boolean };
      if (body.dry_run)
        return ok({
          dry_run: true,
          name: "heating-guide",
          description: "Plan heating.",
          text: TEXT,
          files: ["references/a.md"],
          size: 120,
          skipped: ["logo.png"],
          source: makeSkill().source,
        });
      return {
        status: 201,
        body: { skill: makeSkill(), changed: true, skipped: [] },
      };
    }
    if (method === "GET" && path === `/api/skills/${SHARED_ID}`)
      return ok(detail(makeSkill()));
    if (method === "GET" && path === `/api/skills/${AGENT_SKILL_ID}`)
      return ok(detail(AGENT_SKILL));
    if (method === "GET" && path === `/api/skills/${SHARED_ID}/versions/1`)
      return ok({
        ...detail(makeSkill()).current,
        version: 1,
        text: "old text",
        file_text: {},
      });
    if (method === "POST" && path === `/api/skills/${SHARED_ID}/update`)
      return ok({ skill: makeSkill(), changed: false, skipped: [] });
    if (method === "POST" && path === `/api/skills/${AGENT_SKILL_ID}/promote`)
      return ok(detail({ ...AGENT_SKILL, shared: true, owner_agent_id: null }));
    if (method === "DELETE" && path === `/api/skills/${SHARED_ID}`)
      return ok({ deleted: SHARED_ID });
    if (method === "POST" && path === "/api/skills")
      return { status: 201, body: detail(makeSkill()) };
    return undefined;
  });
}

describe("skills screen", () => {
  it("lists the skills with owner and source", async () => {
    skillsApi();
    renderApp("/skills");
    const table = await screen.findByRole("table");
    expect(within(table).getByText("heating-guide")).toBeInTheDocument();
    expect(within(table).getByText("notes")).toBeInTheDocument();
    expect(within(table).getByText("Shared")).toBeInTheDocument();
    expect(
      await within(table).findByRole("link", { name: "Test agent" }),
    ).toBeInTheDocument();
    expect(
      within(table).getByText(/git https:\/\/git.example.org/),
    ).toBeInTheDocument();
  });

  it("previews and imports a skill from Git", async () => {
    const { calls } = skillsApi();
    renderApp("/skills");
    await userEvent.click(
      await screen.findByRole("button", { name: "Import skill" }),
    );
    const form = screen.getByRole("form", { name: "Import skill" });
    await userEvent.selectOptions(
      within(form).getByLabelText(SKILL_FIELDS.kind.label),
      "git",
    );
    await userEvent.type(
      within(form).getByLabelText(SKILL_FIELDS.url.label),
      "https://git.example.org/team/skills.git",
    );
    await userEvent.type(
      within(form).getByLabelText(SKILL_FIELDS.ref.label),
      "v1",
    );
    await userEvent.type(
      within(form).getByLabelText(SKILL_FIELDS.path.label),
      "skills/heating-guide",
    );
    await userEvent.click(
      within(form).getByRole("button", { name: "Preview" }),
    );
    expect(await within(form).findByText(/logo.png/)).toBeInTheDocument();
    const imports = () =>
      calls.filter(
        (c) => c.method === "POST" && c.path === "/api/skills/import",
      );
    expect(imports()[0]?.body).toEqual({
      kind: "git",
      url: "https://git.example.org/team/skills.git",
      ref: "v1",
      path: "skills/heating-guide",
      dry_run: true,
    });
    await userEvent.click(within(form).getByRole("button", { name: "Import" }));
    await waitFor(() => {
      expect(imports()).toHaveLength(2);
    });
    expect(imports()[1]?.body).toEqual({
      kind: "git",
      url: "https://git.example.org/team/skills.git",
      ref: "v1",
      path: "skills/heating-guide",
    });
    expect(
      await screen.findByRole("heading", { name: "heating-guide" }),
    ).toBeInTheDocument();
  });

  it("creates a skill from SKILL.md text", async () => {
    const { calls } = skillsApi();
    renderApp("/skills");
    await userEvent.click(
      await screen.findByRole("button", { name: "New skill" }),
    );
    const form = screen.getByRole("form", { name: "New skill" });
    await userEvent.click(
      within(form).getByRole("button", { name: "Create skill" }),
    );
    await waitFor(() => {
      expect(
        calls.some((c) => c.method === "POST" && c.path === "/api/skills"),
      ).toBe(true);
    });
  });

  it("shows versions and files, and updates from the source", async () => {
    const { calls } = skillsApi();
    renderApp(`/skills/${SHARED_ID}`);
    expect(
      await screen.findByRole("heading", { name: "heating-guide" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Extra text.")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Promote to shared" }),
    ).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Show version 1" }),
    );
    expect(await screen.findByText("old text")).toBeInTheDocument();
    await userEvent.type(
      screen.getByLabelText(SKILL_FIELDS.updateRef.label),
      "v2",
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Update from source" }),
    );
    expect(await screen.findByRole("status")).toHaveTextContent("same content");
    const update = calls.find(
      (c) => c.path === `/api/skills/${SHARED_ID}/update`,
    );
    expect(update?.body).toEqual({ ref: "v2" });
  });

  it("promotes an agent skill", async () => {
    const { calls } = skillsApi();
    renderApp(`/skills/${AGENT_SKILL_ID}`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Promote to shared" }),
    );
    const dialog = screen.getByRole("dialog");
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Promote" }),
    );
    await waitFor(() => {
      expect(
        calls.some((c) => c.method === "POST" && c.path.endsWith("/promote")),
      ).toBe(true);
    });
  });

  it("deletes a skill after a confirmation", async () => {
    const { calls } = skillsApi();
    renderApp(`/skills/${SHARED_ID}`);
    await userEvent.click(
      await screen.findByRole("button", { name: "Delete skill" }),
    );
    await userEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", {
        name: "Delete",
      }),
    );
    await waitFor(() => {
      expect(calls.some((c) => c.method === "DELETE")).toBe(true);
    });
  });

  it("describes each field of the import and new skill forms", async () => {
    skillsApi();
    renderApp("/skills");
    await userEvent.click(
      await screen.findByRole("button", { name: "Import skill" }),
    );
    const form = screen.getByRole("form", { name: "Import skill" });
    await userEvent.selectOptions(
      within(form).getByLabelText(SKILL_FIELDS.kind.label),
      "git",
    );
    const fields: FieldText[] = [
      SKILL_FIELDS.kind,
      SKILL_FIELDS.url,
      SKILL_FIELDS.ref,
      SKILL_FIELDS.path,
    ];
    for (const text of fields) {
      expect(
        within(form).getByLabelText(text.label),
      ).toHaveAccessibleDescription(
        expect.stringContaining(text.help.slice(0, 30)),
      );
    }
    expect(
      screen.getByLabelText(SKILL_FIELDS.owner.label),
    ).toHaveAccessibleDescription(
      expect.stringContaining(SKILL_FIELDS.owner.help.slice(0, 30)),
    );
    await userEvent.click(screen.getByRole("button", { name: "New skill" }));
    const create = screen.getByRole("form", { name: "New skill" });
    expect(
      within(create).getByLabelText(SKILL_FIELDS.text.label),
    ).toHaveAccessibleDescription(
      expect.stringContaining(SKILL_FIELDS.text.help.slice(0, 30)),
    );
  });
});

describe("skills of the definition form", () => {
  it("adds and pins a skill by name", async () => {
    const { calls } = skillsApi();
    renderApp(`/agents/${AGENT_ID}`);
    const add = await screen.findByLabelText("Add a skill by name");
    await userEvent.type(add, "heating-guide");
    await userEvent.click(screen.getByRole("button", { name: "Add skill" }));
    const version = screen.getByLabelText("Version heating-guide");
    await userEvent.type(version, "2");
    await userEvent.click(screen.getByRole("button", { name: /^Save/ }));
    await waitFor(() => {
      const put = calls.find(
        (c) => c.method === "PUT" && c.path === `/api/agents/${AGENT_ID}`,
      );
      expect(
        (put?.body as { definition: { skills: unknown } } | undefined)
          ?.definition.skills,
      ).toEqual([{ name: "heating-guide", version: 2 }]);
    });
  });
});
