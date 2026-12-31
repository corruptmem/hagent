/**
 * The skills of a machine agent (TASK-210.29): the finder, then one row for
 * each skill of the definition with its switch and its bin. A skill that is
 * off stays in the list, but it is not in `/hagent/run/skills`. The bin takes the
 * skill from this agent only. `agentSkills.ts` makes the changes.
 *
 * The skills of the template of the machine are a group of their own
 * (TASK-297.1): they are in the image, not in the skill library.
 */
import { useQuery } from "@tanstack/react-query";
import { agentQuery, skillsQuery } from "../../../api/queries";
import type { Agent, Skill, SkillRef } from "../../../api/types";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { nameText } from "../../../components/plainText";
import { SkillFinder } from "../../../components/skills/SkillFinder";
import { sourceLabel } from "../../../components/skills/skillSource";
import { EmptyState, Icon, Loading } from "../../../components/ui";
import { AGENT_SKILLS as TEXT, TEMPLATE_TEXT } from "../../../help";
import { TemplateSkills } from "../TemplateOptions";
import { isOn, useSkillChanges } from "../agentSkills";
import { imageQuery } from "../imageQuery";
import { useRowFocus } from "../rowFocus";
import {
  NO_CHOICES,
  changeChoices,
  choiceLabels,
  withSkill,
} from "../templateChoices";
import { useSave } from "../useSave";
import type { PanelProps } from "./registry";

export default function SkillsPanel({ agentId }: PanelProps) {
  const agent = useQuery(agentQuery(agentId));
  const library = useQuery(skillsQuery("shared"));
  const changes = useSkillChanges(agentId);
  const rows = useRowFocus<HTMLDivElement>();
  if (!agent.data)
    return agent.error ? <ErrorMessage error={agent.error} /> : <Loading />;
  const refs = agent.data.definition.skills;
  const names = new Set(refs.map((r) => r.name));
  const known = new Map(library.data?.map((s) => [s.name, s]));
  const gone = changes.removed.filter((r) => !names.has(r.ref.name)).at(-1);
  const { failure } = changes;
  return (
    <div className="machine-skills" {...rows}>
      <OfTheTemplate agent={agent.data} />
      <SkillFinder
        agent={{ names, onAdd: changes.add }}
        onInstalled={(skill) => {
          changes.add(skill.name, true);
        }}
      />
      {failure ? (
        <div className="machine-skills-failure">
          <p>{failure.text}</p>
          <ErrorMessage error={failure.error} />
          <button type="button" className="small" onClick={failure.retry}>
            Try again
          </button>
        </div>
      ) : null}
      <h3 className="machine-previous">{TEXT.title}</h3>
      <ErrorMessage error={library.error} />
      {refs.length ? (
        <ul className="skill-list" aria-label={TEXT.title}>
          {refs.map((ref) => (
            <SkillRow
              key={ref.name}
              skill={ref}
              found={library.data ? (known.get(ref.name) ?? null) : undefined}
              on={changes.busy.get(ref.name) ?? isOn(ref)}
              busy={changes.busy.has(ref.name)}
              onTurn={changes.turn}
              onRemove={changes.remove}
            />
          ))}
        </ul>
      ) : (
        <EmptyState>{TEXT.none}</EmptyState>
      )}
      {/* The status stays in the page, so that a screen reader says it. */}
      <div role="status">
        {gone ? (
          <p
            key={gone.ref.name}
            className="machine-skills-removed"
            data-row={gone.ref.name}
          >
            <span>Removed {gone.ref.name}</span>
            <button
              type="button"
              className="link"
              data-focus=""
              aria-label={`Undo: put ${gone.ref.name} back`}
              aria-busy={changes.busy.has(gone.ref.name)}
              onClick={() => {
                changes.undo(gone);
              }}
            >
              Undo
            </button>
          </p>
        ) : null}
      </div>
    </div>
  );
}

/** The skills in the image of the agent. An image with no manifest, and an agent
 * of an older app, show nothing here. */
function OfTheTemplate({ agent }: { agent: Agent }) {
  const image = useQuery(imageQuery(agent.id));
  const saving = useSave(agent.id);
  const manifest = image.data?.image?.manifest;
  if (image.error) return <ErrorMessage error={image.error} />;
  if (!manifest?.skills.length) return null;
  return (
    <section className="machine-template-skills">
      <h3 className="machine-previous">{TEMPLATE_TEXT.skills}</h3>
      <p className="meta">{TEMPLATE_TEXT.skillsNote}</p>
      <ErrorMessage error={saving.error} labels={choiceLabels(manifest)} />
      <TemplateSkills
        skills={manifest.skills}
        choices={agent.definition.machine.template ?? NO_CHOICES}
        busy={saving.busy}
        onTurn={(name, on) => {
          void saving.save(
            name,
            changeChoices(manifest, (c) => withSkill(c, name, on)),
          );
        }}
      />
    </section>
  );
}

function SkillRow({
  skill,
  found,
  on,
  busy,
  onTurn,
  onRemove,
}: {
  skill: SkillRef;
  /** The skill of the library. Null: it has none. Undefined: not read. */
  found: Skill | null | undefined;
  on: boolean;
  busy: boolean;
  onTurn: (name: string, on: boolean) => void;
  onRemove: (name: string) => void;
}) {
  const { name, version } = skill;
  const label = found ? sourceLabel(found.source) : null;
  const help =
    found === undefined
      ? ""
      : found === null
        ? TEXT.missing
        : version !== null && version > found.version
          ? TEXT.missingVersion
          : nameText(found.description, 400);
  return (
    <li
      data-row={name}
      tabIndex={-1}
      className={on ? undefined : "machine-skill-off"}
      aria-busy={busy}
    >
      <div className="skill-text">
        <span className="skill-name">
          <code>{name}</code>
          {label ? (
            <span
              className={
                label === "GitHub"
                  ? "skill-source skill-source-github"
                  : "skill-source"
              }
            >
              {label}
            </span>
          ) : null}
          {found === null ? (
            <span className="skill-source machine-skill-missing">Missing</span>
          ) : null}
          {version === null ? null : (
            <span className="skill-place">version {version}</span>
          )}
        </span>
        <span className="skill-help">{help}</span>
      </div>
      <label className="switch">
        <input
          type="checkbox"
          role="switch"
          aria-label={`${name} on`}
          checked={on}
          onChange={() => {
            onTurn(name, !on);
          }}
        />
      </label>
      <button
        type="button"
        className="ghost icon-only machine-skill-bin"
        aria-label={`Remove ${name}`}
        title="Remove the skill"
        onClick={() => {
          onRemove(name);
        }}
      >
        <Icon name="trash" size={15} />
      </button>
    </li>
  );
}
