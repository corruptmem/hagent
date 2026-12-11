import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import { api } from "../../api/client";
import { agentsQuery, keys, skillsQuery } from "../../api/queries";
import type { Skill, SkillImport, SkillPreview } from "../../api/types";
import { ErrorMessage } from "../../components/ErrorMessage";
import { formatBytes } from "../../components/format";
import { HelpText, Intro } from "../../components/helpText";
import { helpId } from "../../components/helpProps";
import { visible } from "../../components/plainText";
import { useOneAtATime } from "../../components/useOneAtATime";
import { ActionError } from "../../components/skills/ActionError";
import { SkillReview } from "../../components/skills/SkillReview";
import {
  EmptyState,
  Loading,
  PageHeader,
  StatusChip,
  TableWrap,
} from "../../components/ui";
import { SKILL_FIELDS, SKILL_TEXT } from "../../help";
import { sourceText } from "./skillText";

/** The owner of a skill, as text or a link to the agent. */
export function SkillOwner({
  skill,
  names,
}: {
  skill: Skill;
  names: Map<string, string>;
}) {
  if (skill.owner_agent_id === null)
    return <StatusChip tone="info">{SKILL_TEXT.shared}</StatusChip>;
  return (
    <Link to="/agents/$agentId" params={{ agentId: skill.owner_agent_id }}>
      {names.get(skill.owner_agent_id) ?? skill.owner_agent_id}
    </Link>
  );
}

/** The skill library: a filter by owner, the list and the forms. */
export function SkillsList() {
  const [owner, setOwner] = useState("");
  const skills = useQuery(skillsQuery(owner));
  const agents = useQuery(agentsQuery());
  const [form, setForm] = useState<"import" | "create" | null>(null);
  const names = new Map((agents.data ?? []).map((a) => [a.id, a.name]));

  return (
    <section>
      <PageHeader title="Skills">
        <button
          type="button"
          className="primary"
          onClick={() => {
            setForm("import");
          }}
        >
          Import skill
        </button>
        <button
          type="button"
          onClick={() => {
            setForm("create");
          }}
        >
          New skill
        </button>
      </PageHeader>
      <Intro id="skills" />
      {form === "import" ? (
        <ImportSkill
          onClose={() => {
            setForm(null);
          }}
        />
      ) : null}
      {form === "create" ? (
        <CreateSkill
          onClose={() => {
            setForm(null);
          }}
        />
      ) : null}
      <div className="field">
        <label htmlFor="skill-owner">{SKILL_FIELDS.owner.label}</label>
        <select
          id="skill-owner"
          aria-describedby={helpId("skill.owner")}
          value={owner}
          onChange={(e) => {
            setOwner(e.target.value);
          }}
        >
          <option value="">All</option>
          <option value="shared">Shared</option>
          {(agents.data ?? []).map((a) => (
            <option key={a.id} value={a.id}>
              {a.name}
            </option>
          ))}
        </select>
        <HelpText path="skill.owner" text={SKILL_FIELDS.owner} />
      </div>
      <ErrorMessage error={skills.error} />
      {skills.isPending ? (
        <Loading />
      ) : skills.isError ? null : skills.data.length === 0 ? (
        <EmptyState>{SKILL_TEXT.noSkills}</EmptyState>
      ) : (
        <TableWrap>
          <table className="data">
            <thead>
              <tr>
                <th>Name</th>
                <th>Description</th>
                <th>Owner</th>
                <th>Source</th>
                <th>Version</th>
                <th>Size</th>
              </tr>
            </thead>
            <tbody>
              {skills.data.map((skill) => (
                <tr key={skill.id}>
                  <td>
                    <Link to="/skills/$skillId" params={{ skillId: skill.id }}>
                      {skill.name}
                    </Link>
                  </td>
                  <td>{visible(skill.description)}</td>
                  <td>
                    <SkillOwner skill={skill} names={names} />
                  </td>
                  <td className="muted">{sourceText(skill)}</td>
                  <td>{skill.version}</td>
                  <td>{formatBytes(skill.size)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableWrap>
      )}
    </section>
  );
}

function ImportSkill({ onClose }: { onClose: () => void }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const [kind, setKind] = useState<"url" | "git">("url");
  const [url, setUrl] = useState("");
  const [ref, setRef] = useState("");
  const [path, setPath] = useState("");
  const [preview, setPreview] = useState<SkillPreview | null>(null);
  const body = (): SkillImport => ({
    kind,
    url: url.trim(),
    ...(kind === "git" ? { ref: ref.trim() } : {}),
    ...(path.trim() ? { path: path.trim() } : {}),
  });
  const check = useMutation({
    mutationFn: () => api.previewSkill(body()),
    onSuccess: setPreview,
  });
  const save = useMutation({
    // The install gets the content of the preview, or it fails.
    mutationFn: (seen: SkillPreview) =>
      api.importSkill({
        ...body(),
        commit: seen.source.pin ?? "",
        sha256: seen.sha256,
      }),
    onSuccess: async (result) => {
      await client.invalidateQueries({ queryKey: keys.skills });
      onClose();
      await navigate({
        to: "/skills/$skillId",
        params: { skillId: result.skill.id },
      });
    },
  });
  const install = useOneAtATime(save.mutateAsync);
  const ready = url.trim() !== "" && (kind === "url" || ref.trim() !== "");
  const reset = () => {
    setPreview(null);
  };
  return (
    <form
      className="panel"
      aria-label="Import skill"
      onSubmit={(e) => {
        e.preventDefault();
        if (preview) install(preview);
        else check.mutate();
      }}
    >
      <div className="field">
        <label htmlFor="skill-kind">{SKILL_FIELDS.kind.label}</label>
        <select
          id="skill-kind"
          aria-describedby={helpId("skill.kind")}
          value={kind}
          onChange={(e) => {
            setKind(e.target.value as "url" | "git");
            reset();
          }}
        >
          <option value="url">url</option>
          <option value="git">git</option>
        </select>
        <HelpText path="skill.kind" text={SKILL_FIELDS.kind} />
      </div>
      <div className="field">
        <label htmlFor="skill-url">{SKILL_FIELDS.url.label}</label>
        <input
          id="skill-url"
          type="url"
          aria-describedby={helpId("skill.url")}
          value={url}
          onChange={(e) => {
            setUrl(e.target.value);
            reset();
          }}
        />
        <HelpText path="skill.url" text={SKILL_FIELDS.url} />
      </div>
      {kind === "git" ? (
        <div className="field">
          <label htmlFor="skill-ref">{SKILL_FIELDS.ref.label}</label>
          <input
            id="skill-ref"
            aria-describedby={helpId("skill.ref")}
            value={ref}
            onChange={(e) => {
              setRef(e.target.value);
              reset();
            }}
          />
          <HelpText path="skill.ref" text={SKILL_FIELDS.ref} />
        </div>
      ) : null}
      <div className="field">
        <label htmlFor="skill-path">{SKILL_FIELDS.path.label}</label>
        <input
          id="skill-path"
          aria-describedby={helpId("skill.path")}
          value={path}
          onChange={(e) => {
            setPath(e.target.value);
            reset();
          }}
        />
        <HelpText path="skill.path" text={SKILL_FIELDS.path} />
      </div>
      <ErrorMessage error={check.error} />
      {preview ? (
        <div className="skill-preview" aria-label="Preview">
          <h3>{visible(preview.name)}</h3>
          <p>{visible(preview.description)}</p>
          <SkillReview preview={preview} />
        </div>
      ) : null}
      <ActionError error={save.error} />
      <button
        type="submit"
        className="primary"
        disabled={!ready || check.isPending || save.isPending}
        aria-busy={check.isPending || save.isPending}
      >
        {preview ? SKILL_TEXT.import : SKILL_TEXT.preview}
      </button>{" "}
      <button type="button" onClick={onClose}>
        Cancel
      </button>
    </form>
  );
}

function CreateSkill({ onClose }: { onClose: () => void }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const [text, setText] = useState(
    "---\nname: my-skill\ndescription: What the skill does and when to use it.\n---\n\n",
  );
  const create = useMutation({
    mutationFn: () => api.createSkill({ text }),
    onSuccess: async (skill) => {
      await client.invalidateQueries({ queryKey: keys.skills });
      onClose();
      await navigate({ to: "/skills/$skillId", params: { skillId: skill.id } });
    },
  });
  return (
    <form
      className="panel"
      aria-label="New skill"
      onSubmit={(e) => {
        e.preventDefault();
        create.mutate();
      }}
    >
      <div className="field">
        <label htmlFor="skill-text">{SKILL_FIELDS.text.label}</label>
        <textarea
          id="skill-text"
          aria-describedby={helpId("skill.text")}
          rows={12}
          value={text}
          onChange={(e) => {
            setText(e.target.value);
          }}
        />
        <HelpText path="skill.text" text={SKILL_FIELDS.text} />
      </div>
      <ErrorMessage error={create.error} />
      <button
        type="submit"
        className="primary"
        disabled={!text.trim() || create.isPending}
        aria-busy={create.isPending}
      >
        {SKILL_TEXT.create}
      </button>{" "}
      <button type="button" onClick={onClose}>
        Cancel
      </button>
    </form>
  );
}
