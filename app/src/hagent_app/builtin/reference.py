"""The built-in reference store (task-31.3).

The reference store is a built-in knowledge store. Each agent type with
stores has its own (TASK-231.6), with the same text. It holds reference text
that teaches an agent how hagent works: the definition schema, the rule
template language, the scope model, history and epochs, and
cost and caching. Any agent of the type can attach it with read access.

The app builds the text on each start from the documents in ``docs/`` and
from the definition model. The app image copies ``docs/`` next to ``app/``,
as in a source checkout (see hagent/Dockerfile). An app update therefore
replaces the reference text with the text of the new version.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from hagent_app.agents.definition import AgentDefinition

# In a source checkout, the documents are in ``docs`` at the root of the
# repository. The app image keeps the same layout in /opt/hagent.
DOCS_DIR = Path(__file__).resolve().parents[4] / "docs"

# The fixed ID of the reference store of each agent type (TASK-231.6), so
# that a definition can attach the store on each installation. The code
# agents keep the ID from before the types: their code can hold it.
REFERENCE_STORE_IDS = {
    "code": "00000000000000000000000000000a01",
    "pipeline": "00000000000000000000000000000a02",
}
REFERENCE_STORE_NAME = "hagent-reference"
REFERENCE_STORE_DESCRIPTION = (
    "Reference text about hagent, from the documents of this app version: "
    "the agent definition and its JSON schema, tools and scopes, "
    "rules and the rule template language, triggers, history and epochs, "
    "knowledge stores, wake-ups and reviews, and cost and "
    "caching. The app writes this store on each start. Nobody can change it."
)


class ReferenceSourceError(Exception):
    """A source document or a section of it is missing."""


@dataclass(frozen=True, slots=True)
class Part:
    """One document of the store: a section of a source document."""

    path: str
    source: str
    heading: str | None
    level: int = 2


# Each part names a source document in ``docs/`` and a heading in it. The
# heading text is without the section number, so that a new numbering does
# not break the build. A heading of ``None`` takes the whole document.
PARTS: tuple[Part, ...] = (
    Part("design-terms.md", "design.md", "Terms"),
    Part("design-ownership-and-definition.md", "design.md", "Ownership of data"),
    Part("design-tools-scopes-approval.md", "design.md", "Tools and scopes"),
    Part("design-invocation.md", "design.md", "Invocation"),
    Part("design-rules.md", "design.md", "Rules"),
    Part("design-outputs.md", "design.md", "Outputs and results"),
    Part("design-triggers.md", "design.md", "Triggers"),
    Part(
        "design-knowledge-history-epochs-caching.md",
        "design.md",
        "Knowledge and history",
    ),
    Part("design-wake-ups-and-review.md", "design.md", "Wake-ups and review"),
    Part("design-cost-controls.md", "design.md", "Cost controls"),
    Part("api-agent-definition.md", "api.md", "Agent definition"),
    Part("rule-templates.md", "rule-templates.md", None),
)

_HEADING = re.compile(r"^(#{1,6})\s+(?:\d+(?:\.\d+)*\.?\s+)?(.+?)\s*$")


def section(text: str, heading: str, level: int) -> str:
    """The section of ``text`` under ``heading`` at ``level``.

    The section ends at the next heading of the same or a higher level.
    Headings inside code fences do not count. Raise ``ReferenceSourceError`` if
    the heading is not in the text.
    """
    lines = text.splitlines()
    start: int | None = None
    fence = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        match = None if fence else _HEADING.match(line)
        if match is None:
            continue
        depth = len(match[1])
        if start is None:
            if depth == level and match[2] == heading:
                start = i
        elif depth <= level:
            return "\n".join(lines[start:i]).strip() + "\n"
    if start is None:
        msg = f"no heading {heading!r} at level {level}"
        raise ReferenceSourceError(msg)
    return "\n".join(lines[start:]).strip() + "\n"


def _schema_document() -> str:
    schema = AgentDefinition.model_json_schema(by_alias=True, mode="validation")
    return (
        "# Agent definition JSON schema\n\n"
        "This is the JSON schema of an agent definition in this app version. "
        "The management API returns the same schema at `GET api/agents/schema`. "
        "The manage change tools validate each definition against it.\n\n"
        "```json\n" + json.dumps(schema, indent=1, sort_keys=True) + "\n```\n"
    )


def _index_document() -> str:
    lines = [
        "# hagent reference",
        "",
        "This store holds reference text about hagent for this app version.",
        "The app writes it on each start from the documents of the app.",
        "Read a document, or search the store, before you explain or change",
        "a definition, a rule or a setting.",
        "",
        "Documents:",
        "",
        "- `definition-schema.md`: the JSON schema of an agent definition.",
    ]
    for part in PARTS:
        where = f"section {part.heading!r} of" if part.heading else "the whole of"
        lines.append(f"- `{part.path}`: {where} `docs/{part.source}`.")
    return "\n".join(lines) + "\n"


def reference_documents(docs_dir: Path = DOCS_DIR) -> dict[str, str]:
    """The documents of the reference store: path to Markdown text.

    Raise ``ReferenceSourceError`` if a source document or a section is missing.
    """
    sources: dict[str, str] = {}
    documents = {
        "README.md": _index_document(),
        "definition-schema.md": _schema_document(),
    }
    for part in PARTS:
        if part.source not in sources:
            path = docs_dir / part.source
            try:
                sources[part.source] = path.read_text(encoding="utf-8")
            except OSError as err:
                msg = f"cannot read {path}: {err}"
                raise ReferenceSourceError(msg) from err
        text = sources[part.source]
        if part.heading is not None:
            text = section(text, part.heading, part.level)
        documents[part.path] = text
    return documents
