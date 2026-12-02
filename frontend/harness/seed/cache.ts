import type { CacheLifetimeTable, LibrarySkill } from "../../src/api/types";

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
  },
  {
    name: "systematic-debugging",
    description: "Find the root cause before you fix anything.",
    license: "MIT. LICENSE.txt has the full terms.",
  },
  {
    name: "writing-plans",
    description: "Break a goal into milestones that span turns.",
    license: "MIT. LICENSE.txt has the full terms.",
  },
];
