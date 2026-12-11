import type {
  CacheLifetimeTable,
  LibrarySkill,
  SkillPreview,
  SkillSearch,
} from "../../src/api/types";
import { hexId } from "./util";

/** The lifetime table of the harness (a copy of the test table). */
export const CACHE_LIFETIMES: CacheLifetimeTable = {
  lifetimes: [
    { id: "in_memory", label: "In memory (5 to 10 minutes)" },
    { id: "5m", label: "5 minutes" },
    { id: "30m", label: "30 minutes" },
    { id: "1h", label: "1 hour" },
    { id: "12h", label: "12 hours" },
    { id: "24h", label: "24 hours" },
  ],
  models: {
    "openai:gpt-6-luna": {
      form: "openai_ttl",
      default: "30m",
      default_needs_markers: false,
      lifetimes: [
        {
          id: "30m",
          write_multiplier: 1.25,
          effect: "30 minutes: cache writes cost 1.25x input",
        },
        {
          id: "12h",
          write_multiplier: 2.5,
          effect: "12 hours: cache writes cost 2.5x input",
        },
      ],
    },
    "openai:gpt-5-mini": {
      form: "openai_retention",
      default: null,
      default_needs_markers: false,
      lifetimes: [
        {
          id: "in_memory",
          write_multiplier: 1,
          effect: "In memory (5 to 10 minutes): no cache-write charge",
        },
        {
          id: "24h",
          write_multiplier: 1,
          effect: "24 hours: no cache-write charge",
        },
      ],
    },
  },
  default_cache_lifetime: null,
};

/** The skill library of GET api/agents/library-skills (TASK-115). */
export const LIBRARY_SKILLS: LibrarySkill[] = [
  {
    name: "agent-notes",
    description:
      "Keep AGENTS.md short: findings and caveats go to the knowledge folder.",
    license: null,
    id: null,
    source: null,
  },
  {
    name: "systematic-debugging",
    description: "Find the root cause before you fix anything.",
    license: "MIT. LICENSE.txt has the full terms.",
    id: null,
    source: null,
  },
  {
    name: "writing-plans",
    description: "Break a goal into plan steps that span turns.",
    license: "MIT. LICENSE.txt has the full terms.",
    id: null,
    source: null,
  },
  {
    name: "sql-reports",
    description:
      "Write short reports from a SQLite database. Use it for a table of results.",
    license: null,
    id: hexId(0x5c01, 2),
    source: {
      kind: "git",
      url: "https://github.com/example/agent-skills",
      ref: "HEAD",
      path: "skills/sql-reports",
      pin: "3f".repeat(20),
    },
  },
];

const place = {
  source: "github",
  url: "https://github.com/example/agent-skills",
  ref: "HEAD",
} as const;

/** GET api/skills/find (TASK-230): the same answer for each search. */
export const SKILL_SEARCH: SkillSearch = {
  results: [
    {
      name: "writing-plans",
      description: "Break a goal into plan steps that span turns.",
      source: "library",
      state: "installed",
      skill_id: null,
      url: null,
      ref: null,
      path: null,
    },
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
