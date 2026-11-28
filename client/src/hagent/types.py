"""The types of the entry function (design-code-first 9.1)."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

type InvocationKind = Literal["event", "schedule", "call", "peer", "test"]
type Mode = Literal["live", "shadow", "test"]


class Commit(BaseModel):
    """The commit of the run tree."""

    sha: str | None = None
    dirty: bool = False


class Invocation(BaseModel):
    """One invocation of the entry function.

    The entry function gets the invocation as a plain JSON object.
    ``Invocation.model_validate(invocation)`` gives this typed value.
    """

    model_config = ConfigDict(extra="allow")

    id: str
    agent_id: str
    kind: InvocationKind
    now: str
    mode: Mode
    commit: Commit = Field(default_factory=Commit)
    text: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    caller: dict[str, Any] = Field(default_factory=dict)
    result_schema: dict[str, Any] | None = None


class Result(BaseModel):
    """The result of the entry function. Each field is optional.

    - ``outputs``: values for managed outputs, by key.
    - ``response``: the answer to a ``call`` invocation.
    - ``attention``: a short text for the conversation of the agent, at most
      2000 characters.
    - ``log``: short structured notes for the invocation record.
    """

    model_config = ConfigDict(extra="forbid")

    outputs: dict[str, JsonValue] = Field(default_factory=dict)
    response: JsonValue = None
    attention: str | None = Field(default=None, max_length=2000)
    log: JsonValue = None
