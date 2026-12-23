import type { SkillPreview, SkillSearch } from "../../src/api/types";
import { hexId } from "./util";

const place = {
  source: "github",
  url: "https://github.com/example/agent-skills",
  ref: "HEAD",
} as const;

/** GET api/skills/find (TASK-230): the same answer for each search. */
export const SKILL_SEARCH: SkillSearch = {
  results: [
    {
      ...place,
      name: "pdf-forms",
      description:
        "Read and fill the forms of a PDF file. Use it when a task has a form to fill, a field to check or a page to turn into text.",
      state: "available",
      skill_id: null,
      path: "skills/pdf-forms",
    },
    {
      ...place,
      name: "sql-reports",
      description: "Write short reports from a SQLite database.",
      state: "installed",
      skill_id: hexId(0x5c01, 2),
      path: "skills/sql-reports",
    },
    {
      ...place,
      name: "agent-notes",
      description: "Another skill with the name of a library skill.",
      state: "name_taken",
      skill_id: null,
      url: "https://github.com/example/notes",
      path: null,
    },
  ],
  notice: null,
};

/** The same search after GitHub refused a request. */
export const SKILL_SEARCH_LIMITED: SkillSearch = {
  results: SKILL_SEARCH.results.slice(0, 1),
  notice: {
    code: "rate_limited",
    message: "GitHub limits the number of requests without an account",
    retry_at: "2026-11-30T12:07:00+00:00",
  },
};

/** POST api/skills/import with dry_run. */
export const SKILL_PREVIEW: SkillPreview = {
  dry_run: true,
  name: "pdf-forms",
  description: "Read and fill the forms of a PDF file.",
  text: "---\nname: pdf-forms\ndescription: Read and fill the forms of a PDF file.\nlicense: MIT\n---\n\n# PDF forms\n\n1. List the fields with `scripts/fields.py`.\n2. Write the values to a JSON file.\n3. Fill the form and check each page.\n",
  files: ["references/fields.md", "scripts/fields.py"],
  file_text: {
    "references/fields.md": "# Field types\n\nText, check box, choice.\n",
    "scripts/fields.py": "import sys\n\nprint(sys.argv)\n",
  },
  size: 6240,
  sha256: "cd".repeat(32),
  skipped: ["assets/example.pdf"],
  source: {
    kind: "git",
    url: "https://github.com/example/agent-skills",
    ref: "HEAD",
    path: "skills/pdf-forms",
    pin: "3f".repeat(20),
  },
  commit_link: false,
  model_invocable: true,
  warnings: [],
  changed: true,
};
