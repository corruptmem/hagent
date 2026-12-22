"""Skills that an agent owns.

The tool ``skill.write`` made them. TASK-255.3 removed the tool, and no part of
the app makes a new one, but a database can still hold them."""

from __future__ import annotations

from hagent_app.skills import store
from hagent_app.skills.format import compose_skill
from hagent_app.skills.service import SkillLibrary
from hagent_app.skills.store import Skill, SkillSource


async def own_skill(
    library: SkillLibrary, agent_id: str, name: str, description: str, body: str
) -> Skill:
    """Add a skill that ``agent_id`` owns, or a new version of it."""
    doc = compose_skill(name, description, body)
    db = library._db
    found = await db.run(lambda c: store.find_skill(c, name, agent_id))
    if found is not None:
        skill, _ = await db.run(
            lambda c: store.add_version(c, found.id, doc, author=agent_id)
        )
        return skill
    return await db.run(
        lambda c: store.create_skill(
            c,
            doc,
            owner_agent_id=agent_id,
            source=SkillSource("agent"),
            author=agent_id,
        )
    )
