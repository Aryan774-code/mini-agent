"""Runs the examples in README.md, so the documentation cannot drift from the code."""

from __future__ import annotations

import contextlib
import io
import re
import shlex
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from mini_agent.cli import main

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
_BLOCK = re.compile(r"```(\w*)\n(.*?)\n```", re.DOTALL)
BLOCKS: list[tuple[str, str]] = _BLOCK.findall(README)


def _cli_examples() -> list[tuple[str, str]]:
    """Each offline ``mini-agent run`` command with the output block printed below it."""
    found = []
    for index, (language, body) in enumerate(BLOCKS[:-1]):
        if language == "bash" and body.startswith("mini-agent run") and "--script" in body:
            next_language, output = BLOCKS[index + 1]
            assert next_language == "", f"no output block after: {body}"
            found.append((body, output))
    return found


def _python_examples() -> list[str]:
    return [body for language, body in BLOCKS if language == "python" and "import" in body]


def test_the_readme_has_the_examples_these_tests_expect() -> None:
    assert len(_cli_examples()) == 3
    assert len(_python_examples()) == 3


@pytest.mark.parametrize(("command", "expected"), _cli_examples(), ids=lambda value: value[:60])
def test_cli_examples_print_what_the_readme_shows(
    command: str,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class Terminal(io.StringIO):
        """Answers "n" to the approval question, as the README example does."""

        def isatty(self) -> bool:
            return True

        def readline(self, *args: Any) -> str:
            return "n\n"

    monkeypatch.chdir(ROOT)
    monkeypatch.setattr("sys.stdin", Terminal())
    arguments = shlex.split(command)[1:]

    assert main(arguments) == 0
    captured = capsys.readouterr()

    # The approval question goes to stderr; everything else shown is stdout.
    prompts = [line for line in expected.splitlines() if line.startswith("Approve ")]
    shown = "\n".join(line for line in expected.splitlines() if not line.startswith("Approve "))
    assert captured.out.rstrip("\n") == shown
    # stderr holds the question without the "n" that the person typed.
    assert captured.err == "".join(prompt[:-1] for prompt in prompts)


def _run(source: str, monkeypatch: pytest.MonkeyPatch) -> str:
    # A real module, because dataclasses look their own module up by name.
    module = ModuleType("readme_example")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        exec(compile(source, "<README.md>", "exec"), module.__dict__)  # noqa: S102
    return buffer.getvalue()


def test_first_library_example_prints_its_comments(monkeypatch: pytest.MonkeyPatch) -> None:
    example = next(body for body in _python_examples() if "def add(" in body)
    lines = _run(example, monkeypatch).splitlines()
    assert lines[:2] == ["The sum is 5.", "completed"]
    assert lines[2].startswith("{'name': 'add'")


def test_dataclass_and_approver_example_matches_its_output_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index = next(i for i, (_, body) in enumerate(BLOCKS) if "def place_order(" in body)
    language, expected = BLOCKS[index + 1]
    assert language == ""
    assert _run(BLOCKS[index][1], monkeypatch).rstrip("\n") == expected


def test_parallel_example_reports_events_and_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    example = next(body for body in _python_examples() if "parallel_tools=3" in body)
    lines = _run(example, monkeypatch).splitlines()
    assert lines[0] == "0 task"
    assert lines.count("1 tool_call") == 3 and lines.count("1 tool_result") == 3
    assert lines[-2] == "Fetched: a ok, b ok, c ok."
    assert lines[-1] in ("True", "False")  # the timing line depends on the machine
