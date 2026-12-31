"""``agent-cli`` as a process, with a fake hagent and a scripted model in it.

The first argument is the model: ``echo`` answers with the last line of the prompt,
``fail`` refuses each call, ``long`` answers with more than a pipe holds. The next one
is a text for the inbox ``jobs``, or empty."""

from __future__ import annotations

import shlex
import sys
import warnings
from pathlib import Path

from fake_channel import FakeChannel
from pydantic_ai import ModelHTTPError
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo
from test_agent import FakeModel, Reply, Script, _prompts, _returned

from agent_cli import __main__ as program


def _echo(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
    warnings.warn("a library warns", DeprecationWarning, stacklevel=1)
    warnings.warn("a library warns", UserWarning, stacklevel=1)
    return f"You said: {_prompts(messages)[-1].splitlines()[-1]}"


def _fail(*_: object) -> Reply:
    return ModelHTTPError(500, "m", None)


def _work(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
    """The command runs until the test makes the file ``go``."""
    found = _returned(messages)
    if found is None:
        here = shlex.quote(str(Path.cwd()))
        command = (
            f"touch {here}/runs; until [ -e {here}/go ]; do sleep 0.05; done;"
            " echo NOTIFY_SOCKET is ${NOTIFY_SOCKET-empty}"
        )
        return {"shell": {"command": command}}
    return next(x for x in found.splitlines() if x.startswith("NOTIFY"))


def _long(*_: object) -> Reply:
    return "x" * 300_000


def _tty(messages: list[ModelMessage], _info: AgentInfo) -> Reply:
    found = _returned(messages)
    if found is None:
        command = "(: < /dev/tty) 2>/dev/null && echo shell: a || echo shell: no"
        return {"shell": {"command": command}}
    word = found.partition("shell: ")[2].split()[0]
    return f"the command has {word} terminal"


def main() -> None:
    script, item, *argv = sys.argv[1:]
    fake = FakeChannel()
    if item:
        fake.event("jobs", item)
    scripts: dict[str, Script] = {
        "echo": _echo,
        "fail": _fail,
        "long": _long,
        "work": _work,
        "tty": _tty,
    }
    model = FakeModel(scripts[script])
    program.__dict__["Channel"] = fake.channel
    program.__dict__["build_model"] = lambda key, *_: model.make(key)
    program.main(argv)


if __name__ == "__main__":
    main()
