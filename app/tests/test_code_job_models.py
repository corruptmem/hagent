"""The job models of a code agent (TASK-143).

A code agent has one optional model for each job (``models.jobs``). A job
with no model runs on the chat model. A pipeline agent keeps
``models.summary``.
"""

from __future__ import annotations

import copy
import json
import tomllib
from typing import Any

import pytest
from hagent_app.agents.bounds import bound_errors
from hagent_app.agents.definition import JOB_NAMES, AgentDefinition, ModelJobs
from hagent_app.code.capabilities import (
    PURPOSE_ADVISOR,
    PURPOSE_FILE_UNDERSTANDING,
    PURPOSE_JUDGE,
    PURPOSE_SMART_SEARCH,
    PURPOSE_SUB_AGENT,
)
from hagent_app.code.conversation import PURPOSE_JOBS
from hagent_app.code.goal import PURPOSE_GOAL_VERIFY
from hagent_app.pipeline.turns.summaries import summary_model_ref
from hagent_app.providers.allowed_models import definition_errors
from hagent_app.repos.render import core_data, definition_data, toml_document
from helpers.agents import definition
from helpers.code import CODE_DEFINITION
from pydantic import ValidationError

NANO = {"provider": "openai", "model": "gpt-5-nano"}
SMALL = {"provider": "openrouter", "model": "vendor/small", "reasoning_effort": "low"}


def _code(**models: Any) -> AgentDefinition:
    data = copy.deepcopy(CODE_DEFINITION)
    data["models"] = {**data["models"], **models}
    return AgentDefinition.model_validate_json(json.dumps(data))


def test_an_unset_job_runs_on_the_chat_model() -> None:
    d = _code()
    assert d.models.jobs == ModelJobs()
    for job in JOB_NAMES:
        assert d.models.job(job) == d.models.chat  # type: ignore[arg-type]


def test_a_set_job_runs_on_its_own_model() -> None:
    d = _code(jobs={"advisor": SMALL, "chat_compaction": NANO})
    assert d.models.job("advisor").model == "vendor/small"
    assert d.models.job("advisor").reasoning_effort == "low"
    assert d.models.job("chat_compaction").model == "gpt-5-nano"
    # Another job keeps the chat model.
    assert d.models.job("goal_verify") == d.models.chat
    assert [name for name, _ in d.models.jobs.items()] == [
        "chat_compaction",
        "advisor",
    ]


def test_an_old_definition_with_the_compaction_job_loads() -> None:
    """TASK-174: the job ``compaction`` is gone. An old definition version,
    an old client and an old agent.toml that name it still load, with no
    such job."""
    assert "compaction" not in JOB_NAMES
    assert "compaction" not in ModelJobs.model_fields
    d = _code(jobs={"compaction": NANO, "advisor": SMALL})
    assert [name for name, _ in d.models.jobs.items()] == ["advisor"]
    assert "compaction" not in d.to_data()["models"]["jobs"]
    # The core of an old agent.toml.
    core = tomllib.loads(toml_document(core_data(d)))
    core["models"]["jobs"]["compaction"] = NANO
    back = AgentDefinition.model_validate_json(json.dumps(definition_data(d, core)))
    assert back == d


def test_each_side_purpose_has_its_job() -> None:
    """Each capability with model calls of its own keeps its meter purpose
    and gets the model of its job. The sub-agent helper has no job."""
    assert PURPOSE_JOBS == {
        PURPOSE_ADVISOR: "advisor",
        PURPOSE_JUDGE: "trajectory_judge",
        PURPOSE_SMART_SEARCH: "smart_search",
        PURPOSE_FILE_UNDERSTANDING: "file_understanding",
        PURPOSE_GOAL_VERIFY: "goal_verify",
    }
    assert PURPOSE_SUB_AGENT not in PURPOSE_JOBS
    assert set(PURPOSE_JOBS.values()) <= set(JOB_NAMES)


def test_a_code_agent_takes_no_summary_model() -> None:
    with pytest.raises(ValidationError, match=r"models\.summary is not a field"):
        _code(summary=NANO)


def test_a_pipeline_agent_takes_no_job_models() -> None:
    data = definition(models__jobs={"advisor": NANO})
    with pytest.raises(ValidationError, match=r"models\.jobs is not a field"):
        AgentDefinition.model_validate_json(json.dumps(data))
    # An empty table is the default.
    empty = AgentDefinition.model_validate_json(json.dumps(definition(models__jobs={})))
    assert empty.models.jobs == ModelJobs()


def test_a_pipeline_agent_keeps_its_summary_model() -> None:
    data = definition(models__summary=NANO)
    d = AgentDefinition.model_validate_json(json.dumps(data))
    assert d.models.summary_model.model == "gpt-5-nano"


def test_the_installation_list_checks_each_job_model() -> None:
    d = _code(jobs={"advisor": SMALL, "goal_verify": NANO})
    errors = definition_errors(("openai/*",), d)
    assert [e["loc"] for e in errors] == [["models", "jobs", "advisor"]]


def test_a_sub_agent_job_model_has_no_bound() -> None:
    """TASK-157: models have no bound. The providers component checks each
    model at each call."""

    def model_locs(errors: list[dict[str, Any]]) -> list[Any]:
        return [e["loc"] for e in errors if e["loc"][0] == "models"]

    parent = _code()
    child = _code(jobs={"trajectory_judge": SMALL})
    assert model_locs(bound_errors(child, parent)) == []


def test_the_chat_compaction_job_writes_the_epoch_summary() -> None:
    class _Agent:
        def __init__(self, d: AgentDefinition) -> None:
            self.definition = d
            # TASK-82.2: no runtime settings, so the definition.
            self.effective = d

    code = _code(jobs={"chat_compaction": NANO})
    assert summary_model_ref(_Agent(code)).model == "gpt-5-nano"  # type: ignore[arg-type]
    unset = _code()
    assert summary_model_ref(_Agent(unset)) == unset.models.chat  # type: ignore[arg-type]
    pipeline = AgentDefinition.model_validate_json(
        json.dumps(definition(models__summary=SMALL))
    )
    assert summary_model_ref(_Agent(pipeline)).model == "vendor/small"  # type: ignore[arg-type]


@pytest.mark.parametrize("jobs", [{}, {"advisor": SMALL, "goal_verify": NANO}])
def test_the_jobs_round_trip_through_agent_toml(jobs: dict[str, Any]) -> None:
    """The core of agent.toml holds the jobs, and parses back to the same
    definition, also with no job set."""
    d = _code(jobs=jobs)
    text = toml_document(core_data(d))
    core = tomllib.loads(text)
    back = AgentDefinition.model_validate_json(json.dumps(definition_data(d, core)))
    assert back == d
