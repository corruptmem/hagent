"""The app and the default agent communicate through the channel."""

import ast
from pathlib import Path

import pytest

COMPONENTS = Path(__file__).resolve().parents[2]


def _imports(path: Path, forbidden: str) -> list[int]:
    lines = []
    for node in ast.walk(ast.parse(path.read_bytes(), filename=str(path))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            names = [node.module or ""]
        elif (
            isinstance(node, ast.Call)
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
            and ast.unparse(node.func) in {"importlib.import_module", "__import__"}
        ):
            names = [node.args[0].value]
        else:
            continue
        if any(name.split(".")[0] == forbidden for name in names):
            lines.append(node.lineno)
    return lines


@pytest.mark.parametrize(
    ("component", "forbidden"),
    [
        ("hagentd", "agentd"),
        ("hagentd", "agent_cli"),
        ("default-template", "hagent_app"),
    ],
)
def test_channel_boundary(component: str, forbidden: str) -> None:
    root = COMPONENTS / component
    assert root.is_dir()
    found: list[str] = []
    for folder, dirs, files in root.walk():
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__pycache__"]
        for name in files:
            path = folder / name
            if path.suffix == ".py" or name == "hagent-cli":
                found.extend(
                    f"{path.relative_to(root)}:{line}"
                    for line in _imports(path, forbidden)
                )
    assert not found, f"Imports of {forbidden} in {component}: {found}"


def test_nested_and_aliased_imports(tmp_path: Path) -> None:
    path = tmp_path / "client.py"
    path.write_text(
        "import os, agentd as agent\n"
        "def run():\n"
        "    from agentd.worker import Worker\n"
        "    import agentd_other\n"
    )
    assert _imports(path, "agentd") == [1, 3]


def test_literal_dynamic_imports(tmp_path: Path) -> None:
    path = tmp_path / "client.py"
    path.write_text(
        'importlib.import_module("agentd.channel")\n'
        '__import__("hagent_app")\n'
        'log("agentd")\n'
    )
    assert _imports(path, "agentd") == [1]
    assert _imports(path, "hagent_app") == [2]
