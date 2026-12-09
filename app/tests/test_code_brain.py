"""Tests of the agent brain in the repository (TASK-66.18).

The tests prove the acceptance criteria:

- AC1: a conversation turn reads and writes its history only in the tree,
  and a restart continues from it.
- AC2: the app commits the brain paths at the end of each turn without the
  dirty files of the agent.
- AC3: the tree tools of the agent refuse writes to the brain paths, and
  the worker binds the brain folder read-only.
- AC4: a conversation of the legacy ``SqliteStepStore`` migrates into the
  tree once.
- AC5: operational records stay in the app database and are not written to
  the tree.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hagent_app.code import conversation as conversation_module
from hagent_app.code import history as history_module
from hagent_app.code import step_log
from hagent_app.code.component import CodeComponent
from hagent_app.code.conversation import ConversationRunner, run_id
from hagent_app.code.history import (
    MIGRATED,
    conversation_id,
    copy_runs,
    history_store,
    legacy_store,
    migrate,
)
from hagent_app.code.repo_tools import READ_ONLY_PATTERNS
from hagent_app.code.repo_workspace import RepoFiles, tree_usage
from hagent_app.code.test_runs import copy_tree_for_test
from hagent_app.code.work_log import WORK_LOG_FILE
from hagent_app.code.worker import Worker
from hagent_app.providers.errors import BudgetExceededError
from hagent_app.repos import agent_git, brain, brain_repo
from hagent_app.repos.git import BRANCH_REF
from hagent_app.repos.service import BRAIN_SKIPPED
from hagent_app.sandbox import service as sandbox_service
from hagent_app.sandbox.launcher import Runtime
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.workspaces import WorkspaceReadOnlyError
from pydantic_ai_harness.step_persistence import ContinuableSnapshot, RunRecord
from test_code_conversation import _chat, _text
from test_code_files import Rig, _direct, _entries

# The fixture of the file tool tests, by another name: pytest finds it.
from test_code_files import rig as files_rig  # noqa: F401
from test_code_runtime import _worker_config

HISTORY = ".hagent/history"
# The brain branch of the brain repository (TASK-200): the app commits the
# brain folder there, not to main.
BRAIN = brain_repo.BRAIN_REF


@pytest.fixture
def rig(files_rig: Rig) -> Rig:  # noqa: F811 - the fixture argument
    """The rig of the file tool tests: the runner with the file tools."""
    return files_rig


async def _git(rig: Rig, agent_id: str, *args: str) -> str:
    return await rig.repos.git(agent_id).text(*args)


async def _bgit(rig: Rig, agent_id: str, *args: str) -> str:
    return await rig.repos.brain_git(agent_id).text(*args)


async def _brain_paths(rig: Rig, agent_id: str) -> list[str]:
    out = await _bgit(rig, agent_id, "ls-tree", "-r", "--name-only", BRAIN)
    return out.split()


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {str(r[0]) for r in rows}


def _texts(rig: Rig) -> str:
    messages, _info = rig.script.requests[-1]
    return " ".join(str(m) for m in messages)


async def _provider_call(rig: Rig, agent_id: str, rid: str) -> None:
    """Store a failed ``provider_calls`` row for the invocation ``rid``: the
    test model is not metered, so a failed turn of the rig has no row and
    loses its run folder (TASK-130). A real failed provider call has one."""
    now = datetime.now(UTC).isoformat()
    await rig.h.db.run(
        lambda c: c.execute(
            "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
            " agent_id, provider, call_type, model, status, cost_pusd,"
            " cost_source, invocation_id, purpose) VALUES (?, ?, ?, ?, 'openai',"
            " 'chat', 'm', 'error', 0, 'price_table', ?, 'code_turn')",
            (now, now, now[:10], agent_id, rid),
        )
    )


# ------------------------------------------------------------ AC1


async def test_the_history_is_in_the_tree_and_a_restart_continues(rig: Rig) -> None:
    """AC1: the turn writes its run into ``.hagent/history/`` and no step
    store table. A new runner (an app restart) continues from the tree."""
    before = await rig.h.db.run(_tables)
    agent = await rig.agent()
    outcome = await rig.runner(agent, _chat("FIRST_MESSAGE"), 1)
    assert outcome.ok, outcome.error
    run = rig.tree(agent) / HISTORY / run_id(agent.id, 1)
    assert (run / "run.json").is_file()
    assert (run / step_log.LOG_FILE).is_file()
    assert not list((run / "snapshots").glob("*"))
    assert await rig.h.db.run(_tables) == before
    restarted = ConversationRunner(rig.runner.parts)
    outcome = await restarted(agent, _chat("SECOND_MESSAGE"), 2)
    assert outcome.ok, outcome.error
    assert "FIRST_MESSAGE" in _texts(rig)
    assert "SECOND_MESSAGE" in _texts(rig)
    runs = await restarted.store(agent.id).list_runs(
        conversation_id=conversation_id(agent.id)
    )
    assert [r.run_id for r in runs] == [run_id(agent.id, 1), run_id(agent.id, 2)]


async def test_the_chat_transcript_holds_each_message_and_its_reply(
    rig: Rig,
) -> None:
    """The chat transcript is in the tree, also when compaction drops the
    message from the snapshots."""
    agent = await rig.agent()
    wake = _chat("QUESTION_ONE")
    wake.chat[0]["invocation_id"] = "inv-1"
    outcome = await rig.runner(agent, wake, 1)
    assert outcome.ok, outcome.error
    [entry] = brain.read_chat(rig.tree(agent))
    assert entry["message"] == "QUESTION_ONE"
    assert entry["reply"] == outcome.reply == "done"
    assert entry["invocation_id"] == "inv-1"
    assert entry["turn_id"] == 1
    assert brain.CHAT_FILE in await _brain_paths(rig, agent.id)


# ------------------------------------------------------------ AC2


async def test_the_app_commits_the_brain_paths_only(rig: Rig) -> None:
    """AC2 (TASK-200): one commit of the author ``app`` with the brain
    paths, on the brain branch. ``main`` does not move. The dirty files of
    the agent stay dirty, and their index entries do not change."""
    agent = await rig.agent()
    rig.write(agent, "src/agent/__init__.py", "X = 1\n")
    rig.write(agent, "notes.txt", "untracked\n")
    index_before = await _git(rig, agent.id, "ls-files", "-s", "src")
    head_before = await _git(rig, agent.id, "rev-parse", BRANCH_REF)
    await rig.turn(agent)
    assert await _git(rig, agent.id, "rev-parse", BRANCH_REF) == head_before
    author = await _bgit(rig, agent.id, "log", "-1", "--format=%an", BRAIN)
    assert author.strip() == "app"
    changed = await _bgit(rig, agent.id, "show", "--name-only", "--format=", BRAIN)
    assert changed.split()
    assert all(p.startswith(".hagent/") for p in changed.split())
    assert f"{HISTORY}/{run_id(agent.id, 1)}/run.json" in changed.split()
    changes = await rig.repos.git(agent.id).changes()
    paths = {p for _s, p in changes}
    assert {"src/agent/__init__.py", "notes.txt"} <= paths
    assert not any(p.startswith(".hagent") for p in paths)
    assert await _git(rig, agent.id, "ls-files", "-s", "src") == index_before


def _one_protected_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """The prune protects only the newest complete run. The test sizes its
    bounds for one protected run. The second protected run (TASK-192,
    review S1) has its own test in ``test_brain_commit_memory.py``."""
    monkeypatch.setattr(conversation_module, "PROTECTED_COMPLETE_RUNS", 1)


async def test_runs_past_the_bound_leave_the_tree_and_main(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tree keeps the newest runs only. The commit removes the old run
    from the brain branch; git keeps it in the older commit."""
    _one_protected_run(monkeypatch)
    monkeypatch.setattr(brain, "MAX_TREE_RUNS", 1)
    agent = await rig.agent()
    await rig.turn(agent)
    await rig.turn(agent)
    history = rig.tree(agent) / HISTORY
    assert [p.name for p in history.iterdir()] == [run_id(agent.id, 2)]
    paths = await _brain_paths(rig, agent.id)
    assert not any(run_id(agent.id, 1) in p for p in paths)
    assert any(run_id(agent.id, 2) in p for p in paths)
    assert await rig.repos.git(agent.id).changes() == []
    old = await _bgit(rig, agent.id, "ls-tree", "-r", "--name-only", f"{BRAIN}~1")
    assert run_id(agent.id, 1) in old


# ------------------------------------------------------------ AC3


BRAIN_PATHS = (
    ".hagent",
    ".hagent/chat.jsonl",
    ".hagent/goal.json",
    ".hagent/history/x/run.json",
    ".HAGENT/history",
    "/repo/.hagent/new.txt",
)


async def test_the_executor_refuses_the_brain_paths(rig: Rig) -> None:
    """AC3, layer 2: the executor refuses a write, a new folder and a removal
    of a brain path before the harness handler runs."""
    agent = await rig.agent()
    for path in BRAIN_PATHS:
        for name, args in (
            ("tree.write_file", {"path": path, "content": "x"}),
            ("tree.edit_file", {"path": path, "old_text": "a", "new_text": "b"}),
            ("tree.create_directory", {"path": path}),
            ("tree.remove_path", {"path": path}),
        ):
            result, ran = await _direct(rig, agent, name, args)
            assert result.error_code == "protected_file", (name, path)
            assert ran == [], (name, path)
    entries = await _entries(rig, agent, "tree.write_file")
    assert {e.decision for e in entries} == {"denied"}


@pytest.mark.parametrize("path", BRAIN_PATHS)
async def test_the_backend_refuses_the_brain_paths(rig: Rig, path: str) -> None:
    """AC3, layer 3: the backend refuses each brain path."""
    agent = await rig.agent()
    backend = RepoFiles(rig.tree(agent), agent.id)
    with pytest.raises(WorkspaceReadOnlyError, match="history"):
        await backend.write_bytes(path, b"x")
    with pytest.raises(WorkspaceReadOnlyError):
        await backend.make_dir(path)
    with pytest.raises(WorkspaceReadOnlyError):
        await backend.remove(path)


def test_one_helper_refuses_the_agent_writes_of_the_goal_file() -> None:
    """Lead decision 4 (TASK-100): every refusal of an agent write to the
    goal file goes through ``brain.refuses_agent_write``, so TASK-109 can
    swap it in one place."""
    assert brain.refuses_agent_write(brain.GOAL_FILE)
    assert brain.refuses_agent_write("/repo/.hagent/goal.json")
    assert brain.refuses_agent_write_parts([".hagent", "goal.json"])
    assert not brain.refuses_agent_write("knowledge/goal.json")
    for pattern in brain.APP_OWNED_PATTERNS:
        assert pattern in READ_ONLY_PATTERNS


def test_the_harness_patterns_mark_the_brain_folder_read_only() -> None:
    """AC3, layer 1."""
    assert ".hagent" in READ_ONLY_PATTERNS
    assert ".hagent/**" in READ_ONLY_PATTERNS


async def test_a_model_write_of_the_history_fails_and_a_read_works(rig: Rig) -> None:
    """AC3: through a model turn, the write fails and the history stays. The
    agent can read it."""
    agent = await rig.agent()
    await rig.turn(agent)
    chat = rig.tree(agent) / brain.CHAT_FILE
    before = chat.read_bytes()
    await rig.turn(
        agent,
        ("write_file", {"path": ".hagent/chat.jsonl", "content": "forged"}),
        ("read_file", {"path": ".hagent/chat.jsonl"}),
    )
    assert b"forged" not in chat.read_bytes()
    assert chat.read_bytes().startswith(before)
    text = " ".join(rig.returns() + rig.retries())
    assert "read-only" in text or "history" in text, text
    assert '"message": "work"' in text


async def test_git_restore_refuses_the_brain_paths(rig: Rig) -> None:
    """AC3: ``git.restore`` cannot write the history."""
    agent = await rig.agent()
    await rig.turn(agent)
    for path in (
        ".hagent",
        ".hagent/chat.jsonl",
        ".hagent/goal.json",
        ".HAGENT/history",
    ):
        with pytest.raises(agent_git.AgentGitError) as caught:
            await agent_git.restore(
                rig.repos, agent, ref="main", paths=[path], owner=None
            )
        assert caught.value.code == "protected_file"


async def test_the_agent_commit_keeps_the_brain_of_main(rig: Rig) -> None:
    """AC3: the vetted snapshot of ``git.commit`` leaves the brain paths out,
    so only the app commits them."""
    agent = await rig.agent()
    await rig.turn(agent)
    (rig.tree(agent) / ".hagent/extra.txt").write_text("new")
    rig.write(agent, "src/agent/__init__.py", "X = 2\n")
    git = rig.repos.git(agent.id)
    async with rig.repos.lock(agent.id):
        snap = await agent_git.snapshot(git, rig.tree(agent))
    assert "src/agent/__init__.py" in snap.files
    assert not any(brain.is_brain_path(p) for p in snap.files)
    assert not any(brain.is_brain_path(p) for p in snap.removed)


def test_the_worker_binds_the_brain_folder_read_only(tmp_path: Path) -> None:
    """AC3: the resident worker sees ``/repo/.hagent`` as a read-only mount
    point, after the writable bind of the tree."""
    import dataclasses  # noqa: PLC0415

    runtime = Runtime(rootfs=Path("/srv/root"), drop_user=True, new_keyring=True)
    config = dataclasses.replace(
        _worker_config(tmp_path), app_folders=(brain.BRAIN_DIR,)
    )
    argv = Worker(runtime, config).argv(7, 8, "11,12")
    source = "/data/agents/x/tree/.hagent"
    index = argv.index(source)
    assert argv[index - 1 : index + 2] == ["--ro-bind", source, "/repo/.hagent"]
    assert argv.index("--bind") < index
    plain = Worker(runtime, _worker_config(tmp_path)).argv(7, 8, "11,12")
    assert source not in plain


def test_the_test_copy_leaves_the_brain_folder_out(tmp_path: Path) -> None:
    """A command and a one-off run see no history: a write there stays in
    the copy, and the history does not use up the copy limits."""
    tree = tmp_path / "tree"
    (tree / ".hagent/history").mkdir(parents=True)
    (tree / ".hagent/chat.jsonl").write_text("{}\n")
    (tree / "src").mkdir()
    (tree / "src/a.py").write_text("A = 1\n")
    folder = tmp_path / "copy"
    folder.mkdir()
    copy = copy_tree_for_test(
        tree, [b".hagent/chat.jsonl", b"src/a.py"], {}, folder, max_bytes=10**6
    )
    assert copy.files == 1
    assert (folder / "src/a.py").exists()
    assert not (folder / ".hagent").exists()


def test_ensure_moves_an_entry_of_the_agent_aside(tmp_path: Path) -> None:
    """A symlink or a file at ``.hagent`` is never written through: it moves
    aside, and the app makes a real folder."""
    tree = tmp_path / "tree"
    tree.mkdir()
    target = tmp_path / "outside"
    target.mkdir()
    (tree / ".hagent").symlink_to(target)
    root = brain.ensure(tree)
    assert root == tree / HISTORY
    info = os.lstat(tree / ".hagent")
    assert not (tree / ".hagent").is_symlink()
    assert oct(info.st_mode & 0o777) == oct(brain.FOLDER_MODE)
    assert list(target.iterdir()) == []
    moved = [p for p in tree.iterdir() if p.name.startswith(brain.MOVED_PREFIX)]
    assert len(moved) == 1
    assert moved[0].is_symlink()
    # A second call keeps the folder.
    (tree / ".hagent/history/keep").mkdir()
    brain.ensure(tree)
    assert (tree / ".hagent/history/keep").is_dir()


def test_the_tree_quota_leaves_the_brain_folder_out(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "a.txt").write_text("a")
    before = tree_usage(tree, 1000)
    brain.ensure(tree)
    (tree / ".hagent/history/big").write_bytes(b"x" * 100_000)
    used, count = tree_usage(tree, 1000)
    # Only the size of the tree folder itself can grow (one more name).
    assert count == before[1]
    assert before[0] <= used < before[0] + 4096
    full = sandbox_service.usage(tree, 1000)
    assert full[1] == before[1] + 3
    assert full[0] > used + 100_000


# ------------------------------------------------------------ AC4


async def _fill_legacy(store: Any, agent_id: str, other: str) -> None:
    for owner, turn, text in ((agent_id, 1, "OLD_MESSAGE"), (other, 1, "OTHER")):
        rid = run_id(owner, turn)
        await store.register_run(
            RunRecord(
                run_id=rid,
                conversation_id=conversation_id(owner),
                agent_name="code",
                metadata={"hagent_turn_id": "1", "hagent_event_cursor": "7"},
            )
        )
        await store.save_snapshot(
            ContinuableSnapshot(
                run_id=rid,
                step_index=1,
                conversation_id=conversation_id(owner),
                messages=[
                    ModelRequest(parts=[UserPromptPart(text)]),
                    ModelResponse(parts=[TextPart("ok")]),
                ],
            )
        )


def _migrations(conn: sqlite3.Connection, agent_id: str) -> int:
    row = conn.execute(
        "SELECT count(*) FROM code_repo_events WHERE agent_id = ? AND kind = ?",
        (agent_id, MIGRATED),
    ).fetchone()
    return int(row[0])


async def test_a_legacy_conversation_migrates_into_the_tree_once(
    rig: Rig, tmp_path: Path
) -> None:
    """AC4: the first turn continues from the migrated history. A second
    start does not copy again, also after the operator removed the run."""
    agent = await rig.agent()
    legacy = legacy_store(tmp_path / "legacy.db")
    await _fill_legacy(legacy, agent.id, "f" * 32)
    calls: list[int | None] = []

    async def migrate_one(agent_id: str, store: Any, root: Path) -> None:
        calls.append(
            await migrate(rig.h.db, agent_id, legacy=legacy, target=store, root=root)
        )
        await rig.repos.commit_brain(agent_id, "Move the conversation history")

    rig.runner.parts.migrate = migrate_one
    await rig.runner.prepare(agent.id)
    assert calls == [1]
    root = rig.tree(agent) / HISTORY
    assert [p.name for p in root.iterdir()] == [run_id(agent.id, 1)]
    paths = await _brain_paths(rig, agent.id)
    assert f"{HISTORY}/{run_id(agent.id, 1)}/run.json" in paths
    history = await rig.runner.history(agent.id)
    assert history.cursor == 7
    assert "OLD_MESSAGE" in " ".join(str(m) for m in history.messages)
    outcome = await rig.runner(agent, _chat("NEW_MESSAGE"), 2)
    assert outcome.ok, outcome.error
    assert "OLD_MESSAGE" in _texts(rig)
    assert await rig.h.db.run(lambda c: _migrations(c, agent.id)) == 1
    # A restart: the marker stops a second copy, also of a removed run.
    (root / run_id(agent.id, 1) / "run.json").unlink()
    restarted = ConversationRunner(rig.runner.parts)
    await restarted.prepare(agent.id)
    assert calls == [1, None]
    assert not (root / run_id(agent.id, 1) / "run.json").exists()
    assert await rig.h.db.run(lambda c: _migrations(c, agent.id)) == 1


async def test_copy_runs_is_idempotent(tmp_path: Path) -> None:
    """A second copy writes nothing. A run folder that a failure cut is
    copied again from the start."""
    agent_id = "a" * 32
    legacy = legacy_store(tmp_path / "legacy.db")
    await _fill_legacy(legacy, agent_id, "b" * 32)
    root = tmp_path / "history"
    target = history_store(root)
    assert await copy_runs(agent_id, legacy, target, root) == 1
    files = sorted(p for p in root.rglob("*") if p.is_file())
    data = [p.read_bytes() for p in files]
    assert await copy_runs(agent_id, legacy, target, root) == 0
    assert sorted(p for p in root.rglob("*") if p.is_file()) == files
    assert [p.read_bytes() for p in files] == data
    # A cut run: events but no run record.
    (root / run_id(agent_id, 1) / "run.json").unlink()
    assert await copy_runs(agent_id, legacy, target, root) == 1
    assert sorted(p for p in root.rglob("*") if p.is_file()) == files


class _BrokenStore:
    async def list_runs(self, **_kwargs: Any) -> list[Any]:
        msg = "database disk image is malformed"
        raise sqlite3.DatabaseError(msg)


async def test_a_failed_migration_holds_the_turns_and_tries_again(
    rig: Rig, tmp_path: Path
) -> None:
    """AC4: a failure records no marker, and the turn fails before the model
    runs, so no new conversation starts over the old one. The next try
    migrates."""
    agent = await rig.agent()
    source: list[Any] = [_BrokenStore()]

    async def migrate_one(agent_id: str, store: Any, root: Path) -> None:
        await migrate(rig.h.db, agent_id, legacy=source[0], target=store, root=root)

    rig.runner.parts.migrate = migrate_one
    requests = len(rig.script.requests)
    outcome = await rig.runner(agent, _chat("hello"), 1)
    assert not outcome.ok
    assert outcome.error is not None
    assert outcome.error.startswith("history:")
    assert len(rig.script.requests) == requests
    assert await rig.h.db.run(lambda c: _migrations(c, agent.id)) == 0
    legacy = legacy_store(tmp_path / "legacy.db")
    await _fill_legacy(legacy, agent.id, "c" * 32)
    source[0] = legacy
    outcome = await rig.runner(agent, _chat("hello"), 2)
    assert outcome.ok, outcome.error
    assert "OLD_MESSAGE" in _texts(rig)
    assert await rig.h.db.run(lambda c: _migrations(c, agent.id)) == 1


async def test_a_failed_migration_does_not_stop_the_app_start(rig: Rig) -> None:
    """AC4: the start logs each failure and goes on with the next agent."""
    first = await rig.agent()
    second = await rig.agent()
    prepared: list[str] = []

    class Runner:
        async def prepare(self, agent_id: str) -> None:
            prepared.append(agent_id)
            if agent_id == first.id:
                msg = "broken"
                raise RuntimeError(msg)

    component = SimpleNamespace(
        _repos=SimpleNamespace(service=rig.repos), _code_agents=lambda: True
    )
    await CodeComponent._prepare_histories(
        component,  # type: ignore[arg-type]
        SimpleNamespace(db=rig.h.db),  # type: ignore[arg-type]
        Runner(),
    )
    assert set(prepared) == {first.id, second.id}


async def test_the_migration_opens_no_legacy_store_on_a_new_install(
    rig: Rig,
) -> None:
    """A new install has no legacy tables: the check reads them first, so
    the legacy store never makes them."""
    assert not await rig.h.db.run(history_module.has_legacy_tables)
    assert not {"runs", "events", "snapshots"} & await rig.h.db.run(_tables)


# ------------------------------------------------------------ AC5


async def test_the_brain_holds_no_operational_record(rig: Rig) -> None:
    """AC5: after a turn with a tool call, the brain folder holds the history
    files (with the work log) and the chat transcript only. The audit row is
    in the database."""
    agent = await rig.agent()
    await rig.turn(agent, ("write_file", {"path": "notes.md", "content": "hi"}))
    tree = rig.tree(agent)
    names = {
        p.relative_to(tree / ".hagent").as_posix()
        for p in (tree / ".hagent").rglob("*")
        if p.is_file()
    }
    run = f"history/{run_id(agent.id, 1)}"
    allowed = {
        "chat.jsonl",
        f"{run}/run.json",
        f"{run}/events.jsonl",
        f"{run}/tool_effects.jsonl",
        f"{run}/snapshot-keys.jsonl",
        # TASK-167: the work log of the turn is history of the agent.
        f"{run}/{WORK_LOG_FILE}",
    }
    logs = {f"{run}/{step_log.LOG_FILE}", f"{run}/{step_log.INDEX_FILE}"}
    assert logs <= names
    assert names - logs <= allowed
    assert await _entries(rig, agent, "tree.write_file")


# ------------------------------------------------------------ review


async def test_pruning_keeps_the_run_that_the_next_turn_continues_from(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failed turns that leave no complete snapshot never push the last good
    run out of the tree: the next turn still continues from it."""
    monkeypatch.setattr(brain, "MAX_TREE_RUNS", 1)
    agent = await rig.agent()
    outcome = await rig.runner(agent, _chat("GOOD_TURN"), 1)
    assert outcome.ok, outcome.error

    def fail(_m: Any, _i: Any) -> Any:
        raise ModelAPIError("test-model", "provider down")

    rig.script.reply = fail
    for turn in (2, 3):
        # The failed provider calls keep the runs in the tree.
        await _provider_call(rig, agent.id, run_id(agent.id, turn))
        outcome = await rig.runner(agent, _chat("FAILED_TURN"), turn)
        assert not outcome.ok
    history = rig.tree(agent) / HISTORY
    # The bound holds: the newest run, and the run to continue from.
    names = [p.name for p in history.iterdir()]
    assert 1 <= len(names) <= 2
    assert run_id(agent.id, 3) in names
    rig.script.reply = lambda _m, _i: _text("done")
    outcome = await rig.runner(agent, _chat("NEXT_TURN"), 4)
    assert outcome.ok, outcome.error
    assert "GOOD_TURN" in _texts(rig)


def test_prune_runs_keeps_a_protected_run(tmp_path: Path) -> None:
    """A run that ``protect`` names stays, also when it is the oldest."""
    for index in range(4):
        folder = tmp_path / f"run-{index}"
        folder.mkdir()
        (folder / "run.json").write_text(
            f'{{"started_at": "2026-11-29T0{index}:00:00+00:00"}}'
        )
    removed = brain.prune_runs(tmp_path, 1, frozenset({"run-0"}))
    assert sorted(removed) == ["run-1", "run-2"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["run-0", "run-3"]


async def test_a_brain_file_that_the_app_cannot_read_stays_in_the_branch(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only a path that the tree no longer has leaves the brain branch. A
    refused read (here: above the size limit) keeps the committed bytes."""
    agent = await rig.agent()
    await rig.turn(agent)
    chat = f"{brain.CHAT_FILE}"
    committed = await _bgit(rig, agent.id, "show", f"{BRAIN}:{chat}")
    monkeypatch.setattr(brain, "MAX_FILE_BYTES", 10)
    (rig.tree(agent) / chat).write_text("x" * 100)
    await rig.repos.commit_brain(agent.id, "test")
    assert await _bgit(rig, agent.id, "show", f"{BRAIN}:{chat}") == committed


async def test_a_bad_brain_folder_commits_nothing(rig: Rig) -> None:
    """A brain folder with too many files, or one that is not a folder,
    makes no commit: no file leaves main that the app did not read."""
    agent = await rig.agent()
    await rig.turn(agent)
    head = await _bgit(rig, agent.id, "rev-parse", BRAIN)
    tree = rig.tree(agent)
    folder = tree / ".hagent"
    folder.rename(tree / "elsewhere")
    folder.write_text("not a folder")
    with pytest.raises(brain.BrainError):
        await rig.repos.commit_brain(agent.id, "test")
    assert await _bgit(rig, agent.id, "rev-parse", BRAIN) == head


def test_as_root_a_brain_folder_must_belong_to_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The root checks that the tests without root do not reach."""
    monkeypatch.setattr(brain, "_as_root", lambda: True)
    mode = stat.S_IFDIR | 0o755
    of_agent = os.stat_result((mode, 0, 0, 1, 1000, 1000, 0, 0, 0, 0))
    of_root = os.stat_result((mode, 0, 0, 1, 0, 0, 0, 0, 0, 0))
    assert not brain._good_folder(of_agent)
    assert brain._good_folder(of_root)


def test_as_root_a_brain_folder_of_the_agent_counts_toward_the_quota(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As root, the quota walk skips only a folder of root: a folder that
    the agent made at that name counts."""
    tree = tmp_path / "tree"
    (tree / ".hagent").mkdir(parents=True)
    (tree / ".hagent/big").write_bytes(b"x" * 50_000)
    mine = os.getuid()
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    used, count = sandbox_service.usage(tree, 100, skip=(".hagent",))
    if mine == 0:
        assert count == 0
    else:
        assert count == 2
        assert used > 50_000


# ------------------------------------------------------------ review 2


async def _fill_many(store: Any, agent_id: str, count: int) -> None:
    for turn in range(1, count + 1):
        rid = run_id(agent_id, turn)
        await store.register_run(
            RunRecord(
                run_id=rid,
                conversation_id=conversation_id(agent_id),
                agent_name="code",
                started_at=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=turn),
                metadata={"hagent_turn_id": str(turn), "hagent_event_cursor": "0"},
            )
        )
        await store.save_snapshot(
            ContinuableSnapshot(
                run_id=rid,
                step_index=1,
                conversation_id=conversation_id(agent_id),
                messages=[
                    ModelRequest(parts=[UserPromptPart(f"OLD_{turn}")]),
                    ModelResponse(parts=[TextPart("ok")]),
                ],
            )
        )


def _migrating(rig: Rig, legacy: Any) -> Any:
    async def migrate_one(agent_id: str, store: Any, root: Path) -> None:
        await migrate(rig.h.db, agent_id, legacy=legacy, target=store, root=root)

    return migrate_one


async def test_a_large_legacy_history_reaches_git_in_batches(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1: a legacy conversation with more runs than one commit can hold
    migrates. Each legacy run reaches the git history in commits within
    the file bound, oldest first. Then the tree keeps the newest
    ``MAX_TREE_RUNS`` runs, and the turn runs."""
    monkeypatch.setattr(brain, "MAX_FILES", 40)
    monkeypatch.setattr(brain, "MAX_TREE_RUNS", 5)
    # Each copied run has at least 2 files (run.json and a snapshot), so
    # the old runs need at least 2 commits, and the newest runs one more.
    runs = brain.MAX_FILES + 1
    assert runs > brain.MAX_FILES // 4
    agent = await rig.agent()
    legacy = legacy_store(tmp_path / "legacy.db")
    await _fill_many(legacy, agent.id, runs)
    rig.runner.parts.migrate = _migrating(rig, legacy)
    await rig.runner.prepare(agent.id)
    root = rig.tree(agent) / HISTORY
    assert len(list(root.iterdir())) == brain.MAX_TREE_RUNS
    history = await _bgit(
        rig, agent.id, "log", "--name-only", "--format=", BRAIN, "--", HISTORY
    )
    for turn in range(1, runs + 1):
        assert f"{HISTORY}/{run_id(agent.id, turn)}/run.json" in history.split()
    commits = (await _bgit(rig, agent.id, "rev-list", "--reverse", BRAIN)).split()
    assert len(commits) >= 3
    first = await _bgit(rig, agent.id, "show", "--name-only", "--format=", commits[0])
    assert f"{HISTORY}/{run_id(agent.id, 1)}/run.json" in first.split()
    # The bound is on the files that a commit reads: the added and the
    # changed ones. The last commit also removes the pruned runs.
    for sha in commits:
        names = await _bgit(
            rig, agent.id, "show", "--name-only", "--diff-filter=AM", "--format=", sha
        )
        assert len(names.split()) <= brain.MAX_FILES
    paths = await _brain_paths(rig, agent.id)
    assert f"{HISTORY}/{run_id(agent.id, runs)}/run.json" in paths
    assert not any(run_id(agent.id, 1) + "/" in p for p in paths)
    outcome = await rig.runner(agent, _chat("NEW_MESSAGE"), runs + 1)
    assert outcome.ok, outcome.error
    assert f"OLD_{runs}" in _texts(rig)


async def test_the_prune_keeps_a_run_that_main_lacks(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1: when the commit of an old run fails, that run stays in the tree.
    A later commit puts it in git, and then the prune removes it."""
    monkeypatch.setattr(brain, "MAX_TREE_RUNS", 2)
    agent = await rig.agent()
    legacy = legacy_store(tmp_path / "legacy.db")
    await _fill_many(legacy, agent.id, 4)
    rig.runner.parts.migrate = _migrating(rig, legacy)
    real = rig.repos.commit_brain

    async def broken(agent_id: str, message: str, runs: Any = None) -> str | None:
        if runs is not None:
            msg = "disk full"
            raise brain.BrainError(msg)
        return await real(agent_id, message, runs)

    monkeypatch.setattr(rig.repos, "commit_brain", broken)
    await rig.runner.prepare(agent.id)
    root = rig.tree(agent) / HISTORY
    assert len(list(root.iterdir())) == 4
    monkeypatch.setattr(rig.repos, "commit_brain", real)
    assert (await rig.runner(agent, _chat("NEW"), 5)).ok
    assert sorted(p.name for p in root.iterdir()) == [
        run_id(agent.id, 4),
        run_id(agent.id, 5),
    ]
    history = await _bgit(
        rig, agent.id, "log", "--name-only", "--format=", BRAIN, "--", HISTORY
    )
    for turn in range(1, 6):
        assert f"{HISTORY}/{run_id(agent.id, turn)}/run.json" in history.split()


async def test_a_failed_migration_commit_does_not_hold_the_turns(
    rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1: a commit failure after the copy is logged. ``prepare`` returns,
    and the turn runs and commits."""
    agent = await rig.agent()
    legacy = legacy_store(tmp_path / "legacy.db")
    await _fill_legacy(legacy, agent.id, "d" * 32)
    rig.runner.parts.migrate = _migrating(rig, legacy)
    real = rig.repos.commit_brain
    calls: list[str] = []

    async def broken(agent_id: str, message: str, runs: Any = None) -> str | None:
        calls.append(message)
        if len(calls) == 1:
            msg = "too many files"
            raise brain.BrainError(msg)
        return await real(agent_id, message, runs)

    monkeypatch.setattr(rig.repos, "commit_brain", broken)
    await rig.runner.prepare(agent.id)
    assert calls == ["Move the conversation history"]
    outcome = await rig.runner(agent, _chat("NEW_MESSAGE"), 2)
    assert outcome.ok, outcome.error
    assert "OLD_MESSAGE" in _texts(rig)
    paths = await _brain_paths(rig, agent.id)
    assert f"{HISTORY}/{run_id(agent.id, 1)}/run.json" in paths


async def test_the_transcript_writes_each_invocation_once(rig: Rig) -> None:
    """S2: a message that runs again (after an app stop) keeps its first
    transcript line. An ok turn with an empty reply still writes a line. A
    failed turn writes none."""
    agent = await rig.agent()
    first = _chat("QUESTION")
    first.chat[0]["invocation_id"] = "inv-1"
    assert (await rig.runner(agent, first, 1)).ok
    again = _chat("QUESTION")
    again.chat[0]["invocation_id"] = "inv-1"
    rig.script.reply = lambda _m, _i: _text("second reply")
    assert (await rig.runner(agent, again, 2)).ok
    empty = _chat("SILENT")
    empty.chat[0]["invocation_id"] = "inv-2"
    # The model never gives an empty text (the harness retries it), so the
    # end of the turn gets the empty reply of an ok turn directly.
    await rig.runner._save_brain(agent.id, rig.repos, empty, 3, "")

    def fail(_m: Any, _i: Any) -> Any:
        raise ModelAPIError("test-model", "provider down")

    failed = _chat("LOST")
    failed.chat[0]["invocation_id"] = "inv-3"
    rig.script.reply = fail
    assert not (await rig.runner(agent, failed, 4)).ok
    entries = brain.read_chat(rig.tree(agent))
    assert [(e["invocation_id"], e["reply"]) for e in entries] == [
        ("inv-1", "done"),
        ("inv-2", ""),
    ]


async def test_the_brain_commit_has_a_total_byte_bound(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S3: a brain folder above ``MAX_TOTAL_BYTES`` makes no commit."""
    agent = await rig.agent()
    await rig.turn(agent)
    head = await _git(rig, agent.id, "rev-parse", BRANCH_REF)
    monkeypatch.setattr(brain, "MAX_TOTAL_BYTES", 100)
    (rig.tree(agent) / brain.CHAT_FILE).write_text("x" * 101)
    with pytest.raises(brain.BrainError):
        await rig.repos.commit_brain(agent.id, "test")
    assert await _git(rig, agent.id, "rev-parse", BRANCH_REF) == head


async def test_a_skipped_brain_file_gets_a_repository_event(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S3: the operator sees each brain file that the commit skipped."""
    agent = await rig.agent()
    await rig.turn(agent)
    monkeypatch.setattr(brain, "MAX_FILE_BYTES", 10)
    (rig.tree(agent) / brain.CHAT_FILE).write_text("x" * 100)
    await rig.repos.commit_brain(agent.id, "test")
    events = [e for e in await rig.repos.events(agent.id) if e["kind"] == BRAIN_SKIPPED]
    assert brain.CHAT_FILE in [e["path"] for e in events]


async def test_a_lost_snapshot_logs_a_warning(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """N1: a turn that continues from an older run logs it."""
    agent = await rig.agent()
    assert (await rig.runner(agent, _chat("FIRST"), 1)).ok
    assert (await rig.runner(agent, _chat("SECOND"), 2)).ok
    run = rig.tree(agent) / HISTORY / run_id(agent.id, 2)
    (run / step_log.LOG_FILE).unlink()
    (run / step_log.INDEX_FILE).unlink()
    with caplog.at_level(logging.WARNING):
        history = await rig.runner.history(agent.id)
    assert "FIRST" in " ".join(str(m) for m in history.messages)
    assert "no continuable snapshot" in caplog.text


async def test_an_upper_case_brain_path_is_not_a_dirty_file(rig: Rig) -> None:
    """N2: the dirty check ignores case, as the agent commit does."""
    agent = await rig.agent()
    await rig.turn(agent)
    rig.write(agent, ".HAGENT/x.txt", "x\n")
    rig.write(agent, ".Hagent/sub/y.txt", "y\n")
    rig.write(agent, ".hagentx", "kept\n")
    paths = {p for _s, p in await rig.repos.git(agent.id).changes()}
    assert paths == {".hagentx"}


async def test_an_environment_file_is_a_dirty_file_in_each_case(
    rig: Rig,
) -> None:
    """TASK-109: ``env/`` is no protected top: the agent commit takes each
    change of it, in any case. The judge checks it before the commit."""
    agent = await rig.agent()
    await rig.turn(agent)
    git = rig.repos.git(agent.id)
    for path in ("Env/x.txt", "env/pyproject.toml"):
        rig.write(agent, path, "x\n")
    assert {p for _s, p in await git.changes()} == {"Env/x.txt", "env/pyproject.toml"}
    assert await git.dirty()


@pytest.mark.parametrize("newest", [0, 1])
async def test_a_tree_turn_at_or_above_the_next_turn_fails(
    rig: Rig, newest: int
) -> None:
    """N4: when the tree holds a run of the next turn or of a later turn,
    the turn fails before the model runs, with a clear error."""
    agent = await rig.agent()
    assert (await rig.runner(agent, _chat("FIRST"), 5)).ok
    requests = len(rig.script.requests)
    outcome = await rig.runner(agent, _chat("SECOND"), 5 - newest)
    assert not outcome.ok
    assert outcome.error is not None
    assert "diverged" in outcome.error
    assert len(rig.script.requests) == requests
    assert (await rig.runner(agent, _chat("THIRD"), 6)).ok


# ------------------------------------------------------------ TASK-130


def _run(name: str, hour: int, size: int) -> brain.RunSize:
    return brain.RunSize(f"2026-12-02T{hour:02d}:00:00+00:00", name, 2, size)


def test_the_size_rule_removes_the_oldest_runs_and_keeps_the_protected_one() -> None:
    """TASK-130 AC2: the prune removes the oldest runs until the brain folder
    is at the target. The protected run and the newest run stay, also when
    the folder then stays above the target. The count rule still applies."""
    runs = [_run(f"run-{i}", i, 10) for i in range(6)]
    # 60 bytes of runs and 5 other bytes; a target of 35 removes 3 runs.
    assert brain.prune_plan(runs, 65, keep=50, target=35) == [
        "run-0",
        "run-1",
        "run-2",
    ]
    assert brain.prune_plan(
        runs, 65, keep=50, target=35, protect=frozenset({"run-0"})
    ) == ["run-1", "run-2", "run-3"]
    # The count rule alone.
    assert brain.prune_plan(runs, 65, keep=2, target=1000) == [
        "run-0",
        "run-1",
        "run-2",
        "run-3",
    ]
    # No target reachable: all but the protected and the newest run go.
    assert brain.prune_plan(
        runs, 1000, keep=50, target=1, protect=frozenset({"run-2"})
    ) == ["run-0", "run-1", "run-3", "run-4"]


def test_prune_runs_applies_the_size_rule(tmp_path: Path) -> None:
    """TASK-130 AC2: ``prune_runs`` removes large old run folders."""
    for index in range(4):
        folder = tmp_path / f"run-{index}"
        (folder / "snapshots").mkdir(parents=True)
        (folder / "run.json").write_text(
            f'{{"started_at": "2026-11-29T0{index}:00:00+00:00"}}'
        )
        (folder / "snapshots" / "0.json").write_bytes(b"x" * 1000)
    removed = brain.prune_runs(tmp_path, 50, frozenset({"run-0"}), target=2500)
    assert removed == ["run-1", "run-2"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["run-0", "run-3"]


async def _repo_events(rig: Rig, agent_id: str, kind: str) -> list[str]:
    rows = await rig.h.db.run(
        lambda c: c.execute(
            "SELECT detail FROM code_repo_events WHERE agent_id = ? AND kind = ?",
            (agent_id, kind),
        ).fetchall()
    )
    return [str(r[0]) for r in rows]


async def test_a_brain_above_the_byte_bound_recovers_at_its_next_turn(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-130 AC2: while the brain folder is above ``MAX_TOTAL_BYTES``,
    each full commit fails and records ``brain_commit_failed``; the tree
    keeps each run. With the size rule, the next turn commits the old runs
    in batches, removes them from the tree and commits. git keeps each
    run, and the tree holds at most the target."""
    _one_protected_run(monkeypatch)
    agent = await rig.agent()
    head = (await _git(rig, agent.id, "rev-parse", BRANCH_REF)).strip()
    # Without a size rule, as in 0.5.31: the folder grows past the bound.
    monkeypatch.setattr(brain, "TARGET_TOTAL_BYTES", 10**12)
    monkeypatch.setattr(brain, "MAX_TOTAL_BYTES", 1)
    for turn in range(1, 5):
        outcome = await rig.runner(agent, _chat(f"TURN_{turn}"), turn)
        assert outcome.ok, outcome.error
    assert (await _git(rig, agent.id, "rev-parse", BRANCH_REF)).strip() == head
    failed = await _repo_events(rig, agent.id, brain.BRAIN_FAILED)
    assert failed
    assert "bytes" in failed[-1]
    tree = rig.tree(agent)
    history = tree / HISTORY
    assert len(list(history.iterdir())) == 4
    # The bound now holds about 80 % of the folder, and the target is 3/4
    # of the bound.
    bound = brain.brain_bytes(tree) * 4 // 5
    monkeypatch.setattr(brain, "MAX_TOTAL_BYTES", bound)
    monkeypatch.setattr(brain, "TARGET_TOTAL_BYTES", bound * 3 // 4)
    outcome = await rig.runner(agent, _chat("TURN_5"), 5)
    assert outcome.ok, outcome.error
    assert brain.brain_bytes(tree) <= brain.TARGET_TOTAL_BYTES
    names = sorted(p.name for p in history.iterdir())
    assert run_id(agent.id, 5) in names
    assert len(names) < 5
    # The brain branch holds the tree, and git keeps each run.
    paths = await _brain_paths(rig, agent.id)
    assert f"{HISTORY}/{run_id(agent.id, 5)}/run.json" in paths
    assert not any(run_id(agent.id, 1) + "/" in p for p in paths)
    log = await _bgit(
        rig, agent.id, "log", "--name-only", "--format=", BRAIN, "--", HISTORY
    )
    for turn in range(1, 6):
        assert f"{HISTORY}/{run_id(agent.id, turn)}/run.json" in log.split()
    assert len(await _repo_events(rig, agent.id, brain.BRAIN_FAILED)) == len(failed)


async def test_a_budget_refused_turn_adds_no_run_to_the_history(rig: Rig) -> None:
    """TASK-130 AC1: the meter refuses the model call before the provider,
    so the turn writes no run folder and no snapshot. The next turn
    continues from the run before it."""
    agent = await rig.agent()
    outcome = await rig.runner(agent, _chat("GOOD_TURN"), 1)
    assert outcome.ok, outcome.error

    def broke(_m: Any, _i: Any) -> Any:
        msg = "the daily budget of the agent is used up"
        raise BudgetExceededError(msg, "agent")

    rig.script.reply = broke
    for turn in (2, 3):
        outcome = await rig.runner(agent, _chat("REFUSED_TURN"), turn)
        assert outcome.held
    history = rig.tree(agent) / HISTORY
    assert [p.name for p in history.iterdir()] == [run_id(agent.id, 1)]
    paths = await _brain_paths(rig, agent.id)
    assert not any(run_id(agent.id, 2) in p for p in paths)
    rig.script.reply = lambda _m, _i: _text("done")
    outcome = await rig.runner(agent, _chat("NEXT_TURN"), 4)
    assert outcome.ok, outcome.error
    assert "GOOD_TURN" in _texts(rig)
    assert sorted(p.name for p in history.iterdir()) == [
        run_id(agent.id, 1),
        run_id(agent.id, 4),
    ]


async def test_a_failed_turn_with_a_provider_call_keeps_its_run(rig: Rig) -> None:
    """TASK-130: a turn whose model call reached the provider keeps its run
    folder, also when it failed."""
    agent = await rig.agent()
    outcome = await rig.runner(agent, _chat("GOOD_TURN"), 1)
    assert outcome.ok, outcome.error
    rid = run_id(agent.id, 2)
    await _provider_call(rig, agent.id, rid)

    def fail(_m: Any, _i: Any) -> Any:
        raise ModelAPIError("test-model", "provider down")

    rig.script.reply = fail
    outcome = await rig.runner(agent, _chat("FAILED_TURN"), 2)
    assert not outcome.ok
    assert (rig.tree(agent) / HISTORY / rid / "run.json").is_file()


def _pad_snapshots(run: Path, size: int) -> list[str]:
    """Pad the step log of ``run`` to ``size`` bytes: a reader ignores the
    bytes after the last record of the index. Return the path, relative to
    the tree."""
    log = run / step_log.LOG_FILE
    data = log.read_bytes()
    log.write_bytes(data + b" " * (size - len(data)))
    return [log.relative_to(run.parents[2]).as_posix()]


async def test_the_prune_keeps_a_run_whose_snapshot_git_skipped(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-134: a snapshot above ``MAX_SNAPSHOT_BYTES`` never reaches git,
    and ``main`` keeps its old bytes. The prune keeps that run, up to the newest
    ``MAX_PARTIAL_RUNS`` of such runs. It removes an older one with the
    repository event ``brain_run_dropped``. The full commit still works.
    When git gets the files, the prune removes the runs as usual."""
    _one_protected_run(monkeypatch)
    monkeypatch.setattr(brain, "MAX_TREE_RUNS", 1)
    monkeypatch.setattr(brain, "MAX_PARTIAL_RUNS", 2)
    monkeypatch.setattr(brain, "MAX_FILE_BYTES", 100_000)
    monkeypatch.setattr(brain, "MAX_SNAPSHOT_BYTES", 200_000)
    agent = await rig.agent()
    history = rig.tree(agent) / HISTORY
    skipped: dict[int, list[str]] = {}
    for turn in range(1, 5):
        outcome = await rig.runner(agent, _chat(f"TURN_{turn}"), turn)
        assert outcome.ok, outcome.error
        # The snapshot grows past the file limit after its first commit.
        skipped[turn] = _pad_snapshots(history / run_id(agent.id, turn), 300_000)
    names = sorted(p.name for p in history.iterdir())
    # Run 1 is the oldest of three partial old runs: it went at turn 4.
    assert names == [run_id(agent.id, t) for t in (2, 3, 4)]
    dropped = await rig.repos.events(agent.id)
    lost = [e for e in dropped if e["kind"] == brain.BRAIN_RUN_DROPPED]
    assert [e["path"] for e in lost] == [f"{HISTORY}/{run_id(agent.id, 1)}"]
    assert skipped[1][0] in str(lost[0]["detail"])
    assert not await _repo_events(rig, agent.id, brain.BRAIN_FAILED)
    paths = await _brain_paths(rig, agent.id)
    assert f"{HISTORY}/{run_id(agent.id, 4)}/run.json" in paths
    assert not any(run_id(agent.id, 1) + "/" in p for p in paths)
    # The brain branch holds the old bytes of each skipped snapshot, not
    # the new ones.
    held = await rig.repos.brain_held(agent.id, branch="brain")
    local = brain.run_files(rig.tree(agent), [run_id(agent.id, 2)])
    gap = brain.lacking(local[run_id(agent.id, 2)], held[run_id(agent.id, 2)])
    assert gap == skipped[2]

    # git gets the files: the next turn removes the old runs, with no loss.
    monkeypatch.setattr(brain, "MAX_SNAPSHOT_BYTES", 64 * 1024 * 1024)
    await rig.repos.commit_brain(agent.id, "store the snapshots")
    outcome = await rig.runner(agent, _chat("TURN_5"), 5)
    assert outcome.ok, outcome.error
    assert [p.name for p in history.iterdir()] == [run_id(agent.id, 5)]
    events = await rig.repos.events(agent.id)
    assert len([e for e in events if e["kind"] == brain.BRAIN_RUN_DROPPED]) == 1
    log = await _bgit(
        rig, agent.id, "log", "--name-only", "--format=", BRAIN, "--", HISTORY
    )
    for turn in (2, 3, 4):
        assert skipped[turn][0] in log.split()


async def test_a_snapshot_above_the_file_limit_reaches_git(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-134 AC1: a snapshot between ``MAX_FILE_BYTES`` and
    ``MAX_SNAPSHOT_BYTES`` reaches git in each commit. The prune then
    removes its run as usual, with no ``brain_run_dropped``. Each other
    brain file keeps the limit ``MAX_FILE_BYTES``. A batch of old runs
    holds such a snapshot too."""
    _one_protected_run(monkeypatch)
    monkeypatch.setattr(brain, "MAX_TREE_RUNS", 1)
    monkeypatch.setattr(brain, "MAX_FILE_BYTES", 200_000)
    monkeypatch.setattr(brain, "MAX_SNAPSHOT_BYTES", 1_000_000)
    agent = await rig.agent()
    tree = rig.tree(agent)
    history = tree / HISTORY
    padded: dict[int, list[str]] = {}
    for turn in (1, 2, 3):
        outcome = await rig.runner(agent, _chat(f"TURN_{turn}"), turn)
        assert outcome.ok, outcome.error
        padded[turn] = _pad_snapshots(history / run_id(agent.id, turn), 300_000)
        await rig.repos.commit_brain(agent.id, f"store turn {turn}")
    assert [p.name for p in history.iterdir()] == [run_id(agent.id, 3)]
    assert not await _repo_events(rig, agent.id, brain.BRAIN_RUN_DROPPED)
    assert not await _repo_events(rig, agent.id, BRAIN_SKIPPED)
    log = await _bgit(
        rig, agent.id, "log", "--name-only", "--format=", BRAIN, "--", HISTORY
    )
    for turn in (1, 2, 3):
        assert padded[turn][0] in log.split()
    held = await rig.repos.brain_held(agent.id, branch="brain")
    assert held[run_id(agent.id, 3)][padded[3][0]] == 300_000

    # A batch of old runs reads the large snapshot too.
    read = brain.files(tree, [run_id(agent.id, 3)])
    assert not read.skipped
    assert len(read.found[padded[3][0]]) == 300_000

    # Each other brain file keeps the smaller limit.
    (tree / brain.CHAT_FILE).write_text("x" * 300_000)
    await rig.repos.commit_brain(agent.id, "big chat")
    events = await rig.repos.events(agent.id)
    skipped = [e["path"] for e in events if e["kind"] == BRAIN_SKIPPED]
    assert skipped == [brain.CHAT_FILE]


def test_file_limit_raises_only_the_snapshot_files() -> None:
    """TASK-134: only ``.hagent/history/<run>/snapshots/<file>`` gets the
    snapshot limit."""
    snap = brain.MAX_SNAPSHOT_BYTES
    other = brain.MAX_FILE_BYTES
    assert snap > other
    assert brain.file_limit(f"{HISTORY}/run-1/snapshots/7.json") == snap
    for path in (
        brain.CHAT_FILE,
        f"{HISTORY}/run-1/events.jsonl",
        f"{HISTORY}/run-1/snapshots",
        f"{HISTORY}/run-1/snapshots/a/7.json",
        f"{HISTORY}/snapshots/7.json",
        f"{brain.BRAIN_DIR}/x/run-1/snapshots/7.json",
    ):
        assert brain.file_limit(path) == other, path
    # One run with one snapshot at the limit fits in one batch.
    assert snap + 2 * other < brain.MAX_TOTAL_BYTES


def test_lacking_compares_the_size_and_never_matches_a_symlink(
    tmp_path: Path,
) -> None:
    """TASK-134: a run file that ``main`` lacks (a snapshot above the file
    limit at its first commit), holds with another size, or that is a
    symlink is lacking."""
    run = tmp_path / HISTORY / "run-1"
    run.mkdir(parents=True)
    (run / "run.json").write_text("{}")
    (run / "big.json").write_text("x" * 10)
    (run / "new.json").write_text("x" * 20)
    (run / "link").symlink_to(run / "run.json")
    local = brain.run_files(tmp_path, ["run-1", "nope", "../x"])
    assert list(local) == ["run-1"]
    prefix = f"{HISTORY}/run-1"
    held = {f"{prefix}/run.json": 2, f"{prefix}/big.json": 5, f"{prefix}/link": 2}
    assert brain.lacking(local["run-1"], held) == [
        f"{prefix}/big.json",
        f"{prefix}/link",
        f"{prefix}/new.json",
    ]
