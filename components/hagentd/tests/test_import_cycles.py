"""Each package imports alone, in a fresh interpreter.

The test session imports modules in one order. That order can hide an
import cycle: a module that fails when it is the first import works when an
earlier test already loaded its dependencies. This test makes each module
the first app module that a process imports.

A new interpreter for each module costs about 1 s of CPU, mostly for the
third-party packages. So one new interpreter (``_SCRIPT``) loads the
third-party modules that the app uses, and no app module. Then it forks one
child for each app module. The child imports the module and exits. A
third-party module cannot hide a cycle between app modules.
"""

from __future__ import annotations

import json
import os
import pkgutil
import subprocess
import sys
from pathlib import Path

import hagent_app

# Modules that a build step imports alone (the image build runs
# ``python -m hagent_app.client_library.generate``).
_ENTRY_MODULES = ("hagent_app.client_library.generate", "hagent_app.__main__")

# The child processes that run at the same time.
_PARALLEL = 4


def _top_level_modules() -> list[str]:
    names = [
        f"hagent_app.{info.name}"
        for info in pkgutil.iter_modules(hagent_app.__path__)
        if info.name != "__main__"
    ]
    return ["hagent_app", *sorted(names)]


_MODULES = [*_top_level_modules(), *_ENTRY_MODULES]

# argv: the number of parallel children, then the modules. Prints a JSON
# object: module -> error, for each module that failed.
_SCRIPT = """
import gc, importlib, json, os, sys, traceback

parallel, modules = int(sys.argv[1]), sys.argv[2:]


def is_app(name):
    # The app, the client library and the packages of the tests.
    return name.split(".")[0].startswith("hagent")


def run_child(target):
    # Run target() in a child process. Return (pid, read end of its pipe).
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read)
        code = 0
        try:
            text = target()
        except BaseException:
            text, code = traceback.format_exc(), 1
        with os.fdopen(write, "w") as out:
            out.write(text)
        os._exit(code)
    os.close(write)
    return pid, read


def finish(pid, read):
    with os.fdopen(read) as stream:
        text = stream.read()
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), text


def third_party():
    for module in modules:
        try:
            importlib.import_module(module)
        except BaseException:
            pass
    return json.dumps([n for n in sys.modules if not is_app(n)])


# 1. A child imports every app module and names the other modules it loaded.
code, text = finish(*run_child(third_party))
assert code == 0, text
# 2. This process loads those modules. Some cannot load alone: skip them.
for name in json.loads(text):
    if name not in sys.modules:
        try:
            importlib.import_module(name)
        except BaseException:
            pass
assert not [n for n in sys.modules if is_app(n)], "an app module loaded"
# The objects of this process stay: no child searches them for garbage.
gc.disable()
gc.freeze()
# 3. One child for each app module, ``parallel`` at a time.
errors, running, queue = {}, [], list(modules)
while queue or running:
    while queue and len(running) < parallel:
        module = queue.pop(0)
        target = lambda module=module: importlib.import_module(module) and ""
        running.append((module, *run_child(target)))
    module, pid, read = running.pop(0)
    code, text = finish(pid, read)
    if code != 0:
        errors[module] = text
print(json.dumps(errors))
"""


def _import_each_alone(modules: list[str], path: Path | None = None) -> dict[str, str]:
    """Import each module first in a process. Return module -> error.

    ``path`` goes in front of the module search path."""
    env = dict(os.environ)
    if path is not None:
        env["PYTHONPATH"] = os.pathsep.join(
            p for p in (str(path), env.get("PYTHONPATH")) if p
        )
    result = subprocess.run(  # noqa: S603 - fixed interpreter and script
        [sys.executable, "-c", _SCRIPT, str(_PARALLEL), *modules],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    errors: dict[str, str] = json.loads(result.stdout.splitlines()[-1])
    return errors


def test_module_list_covers_packages() -> None:
    assert "hagent_app.tools" in _MODULES
    assert "hagent_app.pins" in _MODULES
    # TASK-159 removed the approvals package.
    assert "hagent_app.approvals" not in _MODULES
    # TASK-255.4 removed the code harness.
    assert "hagent_app.client_library" in _MODULES


def test_each_module_imports_alone() -> None:
    errors = _import_each_alone(_MODULES)
    assert not errors, "\n".join(f"{m}:\n{e}" for m, e in errors.items())


def test_the_check_finds_a_cycle_that_the_import_order_hides(
    tmp_path: Path,
) -> None:
    """``a`` imports ``b``, and ``b`` needs a name of ``a``. ``b`` first
    works; ``a`` first fails. A missing module fails too, and the others
    still pass."""
    package = tmp_path / "hagent_cycle_test"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "a.py").write_text("import hagent_cycle_test.b\nX = 1\n")
    (package / "b.py").write_text("from hagent_cycle_test.a import X\n")
    modules = ["hagent_cycle_test.b", "hagent_cycle_test.a", "hagent_cycle_test.c"]
    errors = _import_each_alone(modules, tmp_path)
    assert sorted(errors) == ["hagent_cycle_test.a", "hagent_cycle_test.c"]
    assert "partially initialized" in errors["hagent_cycle_test.a"]
    assert "ModuleNotFoundError" in errors["hagent_cycle_test.c"]
