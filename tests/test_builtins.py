"""Tests for the built-in tools: calculator, file search, clock and notes."""

from __future__ import annotations

import json
import math
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mini_agent.builtins import (
    NotesStore,
    calculator,
    default_registry,
    evaluate,
    make_current_time,
    make_file_search,
    make_notes_tools,
)
from mini_agent.tools import ToolError
from mini_agent.types import ToolCall

# --- calculator -------------------------------------------------------------


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("1 + 2 * 3", 7),
        ("(1 + 2) * 3", 9),
        ("-4 + +2", -2),
        ("7 // 2", 3),
        ("7 % 4", 3),
        ("2 ** 10", 1024),
        ("10 / 4", 2.5),
        ("round(12 * 19.99, 2)", 239.88),
        ("max(3, 9, 4) - min(3, 9, 4)", 6),
        ("abs(-3.5)", 3.5),
        ("floor(2.7) + ceil(2.1)", 5),
    ],
)
def test_calculator_evaluates_arithmetic(expression: str, expected: float) -> None:
    assert evaluate(expression) == expected


def test_calculator_supports_constants_and_functions() -> None:
    assert evaluate("sqrt(16)") == 4.0
    assert evaluate("cos(pi)") == pytest.approx(-1.0)
    assert evaluate("log(e)") == pytest.approx(1.0)
    assert calculator.invoke({"expression": "2 * (3 + 4)"}) == "14"


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').system('echo hi')",
        "open('secrets.txt').read()",
        "(1).__class__",
        "[1, 2][0]",
        "'a' * 3",
        "lambda: 1",
        "x + 1",
        "1 if True else 2",
        "[i for i in range(3)]",
        "1; 2",
        "abs(x=1)",
        "1 << 4",
        "True + 1",
        "",
        "2 +",
    ],
)
def test_calculator_rejects_everything_outside_the_allow_list(expression: str) -> None:
    with pytest.raises(ToolError):
        evaluate(expression)


def test_calculator_limits_expensive_or_undefined_maths() -> None:
    for expression in ["1 / 0", "2 ** 100000", "9 ** 999 ** 9", "(-8) ** 0.5", "sqrt(-1)", "exp(1000)"]:
        with pytest.raises(ToolError):
            evaluate(expression)
    with pytest.raises(ToolError, match="too long"):
        evaluate("1+" * 150 + "1")


def test_calculator_never_calls_eval(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("eval/exec must not be used")

    monkeypatch.setattr("builtins.eval", forbidden)
    monkeypatch.setattr("builtins.exec", forbidden)
    assert evaluate("2 + 2") == 4
    assert math.isclose(evaluate("sqrt(2) ** 2"), 2.0)


# --- file search ------------------------------------------------------------


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    root = tmp_path / "sandbox"
    (root / "sub").mkdir(parents=True)
    (root / "a.txt").write_text("alpha\nBeta widget\ngamma\n", encoding="utf-8")
    (root / "sub" / "b.md").write_text("another WIDGET here\n", encoding="utf-8")
    (root / "blob.bin").write_bytes(b"\xff\xfe\x00widget\x80")
    (tmp_path / "outside.txt").write_text("widget secret\n", encoding="utf-8")
    return root


def test_search_finds_matches_recursively_and_ignores_case(sandbox: Path) -> None:
    search = make_file_search(sandbox)
    assert search.invoke({"query": "widget"}) == (
        "a.txt:2: Beta widget\nsub/b.md:1: another WIDGET here"
    )


def test_search_respects_pattern_and_max_results(sandbox: Path) -> None:
    search = make_file_search(sandbox)
    assert search.invoke({"query": "widget", "pattern": "*.md"}) == "sub/b.md:1: another WIDGET here"
    assert search.invoke({"query": "widget", "max_results": 1}) == "a.txt:2: Beta widget"


def test_search_reports_no_matches(sandbox: Path) -> None:
    search = make_file_search(sandbox)
    assert search.invoke({"query": "zebra"}) == "No matches for 'zebra' in 2 file(s)."


@pytest.mark.parametrize("pattern", ["../*", "..\\*", "sub/../../*", "/etc/*", "C:\\*", "\\\\host\\share\\*"])
def test_search_rejects_patterns_that_leave_the_sandbox(sandbox: Path, pattern: str) -> None:
    search = make_file_search(sandbox)
    with pytest.raises(ToolError, match="relative glob"):
        search.invoke({"query": "widget", "pattern": pattern})


def test_search_does_not_follow_symlinks_out_of_the_sandbox(sandbox: Path) -> None:
    link = sandbox / "escape.txt"
    try:
        os.symlink(sandbox.parent / "outside.txt", link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this system")
    assert "secret" not in make_file_search(sandbox).invoke({"query": "widget"})


def test_search_requires_a_query_and_an_existing_sandbox(sandbox: Path, tmp_path: Path) -> None:
    with pytest.raises(ToolError):
        make_file_search(sandbox).invoke({"query": "  "})
    with pytest.raises(ValueError):
        make_file_search(tmp_path / "missing")


# --- clock ------------------------------------------------------------------


def test_current_time_uses_the_injected_clock_and_reports_utc() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    fixed = datetime(2026, 12, 28, 11, 30, 15, 999, tzinfo=ist)
    current_time = make_current_time(lambda: fixed)
    assert current_time.invoke({}) == "2026-12-28T06:00:15+00:00 (Monday)"
    assert current_time.parameters["properties"] == {}


# --- notes ------------------------------------------------------------------


def test_notes_tools_add_list_and_search() -> None:
    add_note, list_notes, search_notes = make_notes_tools(NotesStore())
    assert list_notes.invoke({}) == "No notes yet."
    assert add_note.invoke({"text": "  Buy milk "}) == "Saved note 1."
    assert add_note.invoke({"text": "Call the bank"}) == "Saved note 2."
    assert list_notes.invoke({}) == "1. Buy milk\n2. Call the bank"
    assert search_notes.invoke({"query": "BANK"}) == "2. Call the bank"
    assert search_notes.invoke({"query": "taxes"}) == "No notes match 'taxes'."
    with pytest.raises(ToolError):
        add_note.invoke({"text": "   "})


def test_notes_persist_to_a_json_file(tmp_path: Path) -> None:
    path = tmp_path / "data" / "notes.json"
    NotesStore(path).add("first")
    assert json.loads(path.read_text(encoding="utf-8")) == [{"id": 1, "text": "first"}]

    reopened = NotesStore(path)
    assert reopened.add("second").id == 2
    assert [note.text for note in reopened.all()] == ["first", "second"]


# --- default registry -------------------------------------------------------


def test_default_registry_contains_every_builtin(sandbox: Path) -> None:
    registry = default_registry(sandbox)
    assert [item.name for item in registry.tools()] == [
        "add_note",
        "calculator",
        "current_time",
        "list_notes",
        "search_files",
        "search_notes",
    ]
    result = registry.execute(ToolCall("c1", "calculator", {"expression": "6 * 7"}))
    assert (result.content, result.is_error) == ("42", False)
