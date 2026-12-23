import type { SkillSource } from "../../api/types";

const GITHUB = "https://github.com/";

/** The repository `owner/name` of a source on GitHub, or null. */
export function githubRepository(url: string | null): string | null {
  return url?.startsWith(GITHUB) ? url.slice(GITHUB.length) : null;
}

/** The place of a skill on GitHub, as a person reads it. */
export function placeText(url: string | null, path: string | null): string {
  const base = (url ?? "").replace(/^https:\/\//, "");
  return path ? `${base}/${path}` : base;
}

/** The short name of the source of a skill. */
export function sourceLabel(source: SkillSource): string {
  if (githubRepository(source.url) !== null) return "GitHub";
  return { git: "Git", url: "Web", operator: "Own", agent: "Agent" }[
    source.kind
  ];
}
