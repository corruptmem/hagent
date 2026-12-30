"""``agent-cli`` as a process, with a fake hagent and a scripted model in it.

The first argument is the model: ``echo`` answers with the last line of the prompt,
``fail`` refuses each call, ``long`` answers with more than a pipe holds. The next one
is a text for the inbox ``jobs``, or empty."""

from __future__ import annotations

import sys
import warnings

from fake_channel import FakeChannel
from pydantic_ai import ModelHTTPError
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo
from test_agent import FakeModel, Reply, Script, _prompts

from agent_cli import __main__ as program


def _echo(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
    warnings.warn("a library warns", DeprecationWarning, stacklevel=1)
    warnings.warn("a library warns", UserWarning, stacklevel=1)
    return f"You said: {_prompts(messages)[-1].splitlines()[-1]}"


def _fail(*_: object) -> Reply:
    return ModelHTTPError(500, "m", None)


def _long(*_: object) -> Reply:
    return "x" * 300_000


def main() -> None:
    script, item, *argv = sys.argv[1:]
    fake = FakeChannel()
    if item:
        fake.event("jobs", item)
    scripts: dict[str, Script] = {"echo": _echo, "fail": _fail, "long": _long}
    model = FakeModel(scripts[script])
    program.__dict__["Channel"] = fake.channel
    program.__dict__["build_model"] = lambda key, *_: model.make(key)
    program.main(argv)


if __name__ == "__main__":
    main()
