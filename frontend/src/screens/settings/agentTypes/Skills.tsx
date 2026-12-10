import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { librarySkillsQuery } from "../../../api/queries";
import type { ScopedSettings } from "../../../api/types";
import { ErrorMessage } from "../../../components/ErrorMessage";
import { helpContent, helpId } from "../../../components/helpProps";
import { Loading } from "../../../components/ui";
import { SETTINGS_SECTIONS as SECTION } from "../../../help";
import { formatSetting, text } from "../model";
import { HiddenHelp, SettingCard } from "../parts";
import { usePatch } from "../usePatch";

const PATH = "library_skills_default";

/** What a skill does: the first sentence of its description. The other
 * sentences tell the agent when to use it. */
function summary(description: string): string {
  return /^.*?\.(?=\s|$)/s.exec(description)?.[0] ?? description;
}

function sameSet(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((name) => b.includes(name));
}

/** The skills page: the installed skills, each with a switch for new
 * agents. The finder of TASK-230 goes into the card, above the list. */
export function SkillsPage({ data }: { data: ScopedSettings }) {
  const patch = usePatch();
  const library = useQuery(librarySkillsQuery());
  const defaults = data.defaults.library_skills_default ?? [];
  const stored = data.settings.library_skills_default ?? defaults;
  const [draft, setDraft] = useState<readonly string[] | null>(null);
  const on = draft ?? stored;
  return (
    <SettingCard
      title={SECTION.skills.title}
      help={helpContent(text(PATH))}
      save={{
        dirty: !sameSet(on, stored),
        busy: patch.isPending,
        error: patch.error,
        onSave: () => {
          patch.mutate(
            { library_skills_default: sameSet(on, defaults) ? null : [...on] },
            {
              onSuccess: () => {
                setDraft(null);
              },
            },
          );
        },
      }}
    >
      <ErrorMessage error={library.error} />
      {library.isPending ? <Loading /> : null}
      {library.data ? (
        <div className="setting-table" data-path={PATH}>
          <div className="skill-head" aria-hidden="true">
            <span>Installed skills</span>
            <span>On for new agents</span>
          </div>
          <ul className="skill-list" aria-label="Installed skills">
            {library.data.map((skill) => {
              const checked = on.includes(skill.name);
              return (
                <li key={skill.name}>
                  <div className="skill-text">
                    <span className="skill-name">
                      <code>{skill.name}</code>
                      <span className="skill-source">Library</span>
                    </span>
                    <span className="skill-help">
                      {summary(skill.description)}
                    </span>
                  </div>
                  <label className="switch">
                    <input
                      type="checkbox"
                      role="switch"
                      aria-label={`${skill.name} on for new agents`}
                      aria-describedby={helpId(PATH)}
                      checked={checked}
                      disabled={patch.isPending}
                      onChange={() => {
                        setDraft(
                          checked
                            ? on.filter((name) => name !== skill.name)
                            : [...on, skill.name],
                        );
                      }}
                    />
                  </label>
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}
      <HiddenHelp
        path={PATH}
        defaultText={formatSetting(PATH, defaults) ?? "none"}
      />
    </SettingCard>
  );
}
