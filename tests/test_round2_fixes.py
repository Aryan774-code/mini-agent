"""Regression tests for the 0.2.0 fixes: output cap, docstrings, hidden files, notes, scripts, globs."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Literal

import pytest

from mini_agent import ToolRegistry, tool
from mini_agent.builtins import default_registry
from mini_agent.builtins.files import make_file_reader, make_file_search
from mini_agent.builtins.notes import NotesStore, make_notes_tools
from mini_agent.cli import main
from mini_agent.models import ModelError, ScriptedModel
from mini_agent.tools import ToolError
from mini_agent.types import ToolCall

BIG = 100_000
NOTICE_ROOM = 60  # "\n... [truncated N characters]"


# --- 1. every result is capped --------------------------------------------------


@tool
def shout(size: int) -> str:
    """Fail with a very long message."""
    raise ToolError("x" * size)


@tool
def pick(colour: Literal["red", "green"]) -> str:
    """Pick a colour."""
    return colour


@tool
def crash(size: int) -> str:
    """Fail with an ordinary exception."""
    raise RuntimeError("y" * size)


@pytest.mark.parametrize(
    "call",
    [
        ToolCall("1", "shout", {"size": BIG}),
        ToolCall("2", "pick", {"colour": "z" * BIG}),
        ToolCall("3", "n" * BIG, {}),
        ToolCall("4", "crash", {"size": BIG}),
        ToolCall("5", "pick", {"w" * BIG: 1, "colour": "red"}),
    ],
    ids=["tool-error", "literal-mismatch", "unknown-tool", "exception", "unexpected-argument"],
)
def test_error_results_are_cut_to_the_output_limit(call: ToolCall) -> None:
    registry = ToolRegistry([shout, pick, crash], max_output_chars=500)
    result = registry.execute(call)
    assert result.is_error
    assert len(result.content) <= 500 + NOTICE_ROOM
    assert "[truncated" in result.content


def test_short_errors_and_long_successes_are_unchanged() -> None:
    registry = ToolRegistry([shout, pick], max_output_chars=500)
    assert registry.execute(ToolCall("1", "shout", {"size": 10})).content == "x" * 10
    assert registry.execute(ToolCall("2", "pick", {"colour": "red"})).content == "red"


# --- 3. the whole description reaches the model -------------------------------------


def test_description_includes_everything_before_args() -> None:
    @tool
    def lookup(key: str) -> str:
        """Look a key up.

        Keys are case-sensitive.
        Never pass a secret as the key.

        Use list_keys first if unsure.

        Args:
            key: The key.

        Returns:
            The value.
        """
        return key

    [schema] = ToolRegistry([lookup]).schemas()
    assert schema["description"] == (
        "Look a key up.\n\n"
        "Keys are case-sensitive. Never pass a secret as the key.\n\n"
        "Use list_keys first if unsure."
    )
    assert "The value" not in schema["description"]


def test_description_stops_at_returns_when_there_is_no_args_section() -> None:
    @tool
    def now() -> str:
        """Tell the time.

        Always UTC.

        Returns:
            An ISO timestamp.
        """
        return ""

    assert now.description == "Tell the time.\n\nAlways UTC."


def test_builtin_search_description_mentions_the_output_format(tmp_path: Path) -> None:
    schema = {item["name"]: item for item in default_registry(tmp_path).schemas()}
    assert 'Returns matching lines as "path:line: text".' in schema["search_files"]["description"]


# --- 4. hidden files -----------------------------------------------------------------


@pytest.fixture
def secrets(tmp_path: Path) -> Path:
    (tmp_path / "visible.txt").write_text("token here\n", encoding="utf-8")
    (tmp_path / ".env").write_text("API_TOKEN=hunter2\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("token = abc\n", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / ".npmrc").write_text("authToken=1\n", encoding="utf-8")
    return tmp_path


def test_search_skips_dotfiles_and_dot_directories(secrets: Path) -> None:
    search = make_file_search(secrets)
    for pattern in ("*", "**/*", ".env", ".git/*", ".*", "sub/.npmrc"):
        out = search.invoke({"query": "token", "pattern": pattern})
        assert "hunter2" not in out and "abc" not in out and "authToken" not in out, pattern
    assert search.invoke({"query": "token"}) == "visible.txt:1: token here"


def test_read_file_refuses_hidden_files(secrets: Path) -> None:
    read = make_file_reader(secrets)
    for path in (".env", ".git/config", "sub/.npmrc"):
        with pytest.raises(ToolError, match="hidden files"):
            read.invoke({"path": path})


def test_a_visible_symlink_cannot_reach_a_hidden_file(secrets: Path) -> None:
    try:
        os.symlink(secrets / ".env", secrets / "plain.txt")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this system")
    with pytest.raises(ToolError, match="hidden files"):
        make_file_reader(secrets).invoke({"path": "plain.txt"})
    assert "hunter2" not in make_file_search(secrets).invoke({"query": "token"})


def test_hidden_files_can_be_opted_in(secrets: Path) -> None:
    out = make_file_search(secrets, include_hidden=True).invoke({"query": "token"})
    assert ".env:1: API_TOKEN=hunter2" in out and ".git/config:1: token = abc" in out
    assert "hunter2" in make_file_reader(secrets, include_hidden=True).invoke({"path": ".env"})
    registry = default_registry(secrets, include_hidden=True)
    result = registry.execute(ToolCall("1", "read_file", {"path": ".git/config"}))
    assert "token = abc" in result.content


def test_search_stops_after_the_file_cap(tmp_path: Path) -> None:
    for index in range(10):
        (tmp_path / f"f{index}.txt").write_text("needle\n", encoding="utf-8")
    search = make_file_search(tmp_path, max_files=3)

    out = search.invoke({"query": "needle", "max_results": 100})
    assert out.count("needle") == 3
    assert "Stopped after 3 files" in out
    assert "Stopped after 3 files" in search.invoke({"query": "absent"})
    assert "Stopped" not in make_file_search(tmp_path).invoke({"query": "needle"})
    with pytest.raises(ValueError):
        make_file_search(tmp_path, max_files=0)


# --- 6. notes ------------------------------------------------------------------------


def test_notes_write_error_is_a_tool_error_without_the_path(tmp_path: Path) -> None:
    blocker = tmp_path / "very-secret-folder-name"
    blocker.write_text("a file, not a directory", encoding="utf-8")
    store = NotesStore(blocker / "notes.json")
    add_note = make_notes_tools(store)[0]

    result = ToolRegistry([add_note]).execute(ToolCall("1", "add_note", {"text": "hello"}))

    assert result.is_error
    assert result.content.startswith("The note could not be saved")
    assert "very-secret-folder-name" not in result.content
    assert str(tmp_path) not in result.content
    assert "OSError" not in result.content and "Error:" not in result.content
    assert len(store) == 0


def test_notes_are_written_atomically(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "notes.json"
    store = NotesStore(path)
    store.add("first")
    before = path.read_bytes()

    def failing_replace(src: object, dst: object) -> None:
        # The new content is complete in the temporary file before the swap.
        assert json.loads(Path(str(src)).read_text(encoding="utf-8"))[-1]["text"] == "second"
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", failing_replace)
    with pytest.raises(ToolError, match="No space left on device"):
        store.add("second")

    assert path.read_bytes() == before
    assert [note.text for note in store.all()] == ["first"]
    assert sorted(item.name for item in tmp_path.iterdir()) == ["notes.json"]

    monkeypatch.undo()
    store.add("second")
    assert [note.text for note in NotesStore(path).all()] == ["first", "second"]
    assert sorted(item.name for item in tmp_path.iterdir()) == ["notes.json"]


# --- 7. scripts are validated on load -------------------------------------------------


@pytest.mark.parametrize(
    ("steps", "message"),
    [
        ([{"tool_calls": [{"arguments": {}}]}], "step 1, tool call 1: 'name' is required"),
        ([{"text": "ok"}, {"tool_call": []}], "step 2: unknown key 'tool_call'"),
        ([{"tool_calls": [{"name": "add", "args": {}}]}], "tool call 1: unknown key 'args'"),
        ([{"tool_calls": {"name": "add"}}], "step 1: 'tool_calls' must be a list"),
        ([{"tool_calls": ["add"]}], "step 1, tool call 1: must be an object"),
        ([{"tool_calls": [{"name": "add", "arguments": [1]}]}], "'arguments' must be an object"),
        ([{"tool_calls": [{"name": ""}]}], "'name' is required"),
        ([{"text": 5}], "step 1: 'text' must be a string"),
        (["hello"], "step 1: must be an object"),
    ],
)
def test_malformed_scripts_are_rejected(steps: list[object], message: str, tmp_path: Path) -> None:
    with pytest.raises(ModelError, match=message):
        ScriptedModel(steps)  # type: ignore[arg-type]

    script = tmp_path / "script.json"
    script.write_text(json.dumps({"steps": steps}), encoding="utf-8")
    with pytest.raises(ModelError, match=message):
        ScriptedModel.from_file(script)


def test_cli_exits_two_for_a_malformed_script(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = tmp_path / "script.json"
    script.write_text(json.dumps({"steps": [{"tool_call": [{"name": "calculator"}]}]}), encoding="utf-8")

    assert main(["run", "t", "--script", str(script), "--sandbox", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert "step 1: unknown key 'tool_call' (allowed: text, tool_calls)" in captured.err
    assert captured.out == ""

    script.write_text(json.dumps({"steps": [{"tool_calls": [{"arguments": {}}]}]}), encoding="utf-8")
    assert main(["run", "t", "--script", str(script), "--sandbox", str(tmp_path)]) == 2
    assert "'name' is required" in capsys.readouterr().err


def test_bundled_scripts_are_valid() -> None:
    examples = Path(__file__).resolve().parent.parent / "examples"
    scripts = sorted(examples.glob("*.json"))
    assert scripts
    for script in scripts:
        assert ScriptedModel.from_file(script).remaining > 0


# --- 8. docstring argument parser -----------------------------------------------------


def test_continuation_lines_that_look_like_arguments_stay_in_the_description() -> None:
    @tool
    def send(to: str, mode: str = "fast", note: str = "") -> str:
        """Send something.

        Args:
            to: Who receives it.
            mode: How to send it. One of
                fast: within a day
                slow: within a week
            note (str): Optional text,
                for example: hello
        Returns:
            done: always
        """
        return to

    properties = send.parameters["properties"]
    assert set(properties) == {"to", "mode", "note"}
    assert properties["mode"]["description"] == (
        "How to send it. One of fast: within a day slow: within a week"
    )
    assert properties["note"]["description"] == "Optional text, for example: hello"
    assert properties["to"]["description"] == "Who receives it."


def test_argument_sections_end_at_the_next_heading() -> None:
    @tool
    def f(a: int, b: int = 0) -> int:
        """Do it.

        Args:
            a: First.

        Raises:
            b: not an argument description.
        """
        return a + b

    assert f.parameters["properties"]["a"]["description"] == "First."
    assert "description" not in f.parameters["properties"]["b"]


# --- 9. globs that pathlib rejects ----------------------------------------------------


@pytest.mark.parametrize("pattern", ["a**b", "**b", "a**", "***", "x/a**b/*.txt", "**/a**"])
def test_search_rejects_misplaced_double_star_cleanly(pattern: str, tmp_path: Path) -> None:
    (tmp_path / "ab.txt").write_text("needle\n", encoding="utf-8")
    registry = ToolRegistry([make_file_search(tmp_path)])

    result = registry.execute(ToolCall("1", "search_files", {"query": "needle", "pattern": pattern}))

    assert result.is_error
    assert "ValueError" not in result.content and "failed" not in result.content
    assert result.content.startswith("pattern")


@pytest.mark.parametrize("pattern", ["*", "**", "**/*", "**/*.txt", "*.txt", "[", "[a-", "a?b", "!x", "{a,b}"])
def test_search_never_reports_an_internal_error_for_a_glob(pattern: str, tmp_path: Path) -> None:
    (tmp_path / "ab.txt").write_text("needle\n", encoding="utf-8")
    registry = ToolRegistry([make_file_search(tmp_path)])
    result = registry.execute(ToolCall("1", "search_files", {"query": "needle", "pattern": pattern}))
    assert "search_files failed" not in result.content
