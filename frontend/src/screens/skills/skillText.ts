import type { Skill } from "../../api/types";

/** The source of a skill in one line. */
export function sourceText(skill: Skill): string {
  const s = skill.source;
  if (s.kind === "git")
    return `git ${s.url ?? ""} ${s.ref ?? ""}${s.path ? ` ${s.path}` : ""}`;
  if (s.kind === "url") return `url ${s.url ?? ""}`;
  return s.kind;
}
