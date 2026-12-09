"""The front-end test fixture holds the current definition defaults.

A front-end test checks that the agent form has a control for each field
of this fixture. This test keeps the fixture equal to
``default_definition_data()`` and the built-in prompts (the body of
``GET api/agents/defaults`` without the settings values), so that a new
definition field fails the front-end test until the form has a control for
it.

A second fixture holds the setting names of ``PATCH api/settings``: the
general names and the names of the harness settings without their kind
prefix (TASK-208.4). A front-end test checks that each setting has help
text, so a new setting fails that test until ``frontend/src/help.ts``
explains it.
"""

import json
from pathlib import Path

from hagent_app.agents.definition import default_definition_data
from hagent_app.agents.prompts import effective_prompts
from hagent_app.settings.model import GeneralPatch, HarnessPatch

FIXTURES = (
    Path(__file__).resolve().parents[2] / "frontend" / "src" / "test" / "fixtures"
)
FIXTURE = FIXTURES / "defaults.json"
SETTINGS_FIXTURE = FIXTURES / "settings-names.json"


def test_frontend_defaults_fixture_matches_the_api() -> None:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data == {
        "definition": default_definition_data(),
        "prompts": effective_prompts(None),
    }


def test_frontend_settings_fixture_matches_the_api() -> None:
    names = json.loads(SETTINGS_FIXTURE.read_text(encoding="utf-8"))
    assert names == sorted({*GeneralPatch.model_fields, *HarnessPatch.model_fields})
