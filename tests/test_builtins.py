"""Tests for the built-in tools: calculator, file search, clock and notes."""

from __future__ import annotations

import json
import math
import os
import sys
from collections.abc import Iterator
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
from mini_agent.tools import ToolError, ToolRegistry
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


def test_calculator_limits_the_digits_argument_of_round() -> None:
    # Rounding an int to -N digits computes 10 ** N, which would run for minutes.
    with pytest.raises(ToolError, match="Too many digits to round"):
        evaluate("round(7, -1000000000)")
    assert evaluate("round(1250, -2)") == 1200


@pytest.mark.parametrize("expression", ["1e999", "1e308 * 10", "1e999 - 1e999"])
def test_calculator_reports_overflow_instead_of_inf_or_nan(expression: str) -> None:
    with pytest.raises(ToolError, match="too large or undefined"):
        evaluate(expression)


def test_calculator_explains_results_with_too_many_digits() -> None:
    huge = "*".join(["2**1000"] * 15)  # 4516 digits; Python refuses to print more than 4300
    with pytest.raises(ToolError, match="too many digits to display"):
        calculator.invoke({"expression": huge})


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
    first, note = search.invoke({"query": "widget", "max_results": 1}).splitlines()
    assert first == "a.txt:2: Beta widget"
    assert "there are more" in note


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


def test_one_unusable_path_does_not_fail_the_whole_search(sandbox: Path) -> None:
    try:
        os.symlink("loop.txt", sandbox / "loop.txt")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this system")
    # Python 3.11 and 3.12 raise RuntimeError when resolving a symlink loop.
    result = make_file_search(sandbox).invoke({"query": "widget", "pattern": "*.txt"})
    assert result == "a.txt:2: Beta widget"


def test_search_line_numbers_match_editors_and_ignore_a_bom(sandbox: Path) -> None:
    (sandbox / "c.log").write_bytes(b"\xef\xbb\xbfgizmo one\r\npage\x0cbreak\r\ngizmo two\r\n")
    search = make_file_search(sandbox)
    assert search.invoke({"query": "gizmo"}) == "c.log:1: gizmo one\nc.log:3: gizmo two"


@pytest.mark.parametrize(
    ("line", "query", "shown"),
    [
        # Short enough: as it is.
        ("  " + "x" * 190 + "needle    ", "needle", "x" * 190 + "needle"),
        ("x" * 194 + "needle", "needle", "x" * 194 + "needle"),
        # In the first 197 characters: the line from its start.
        ("x" * 191 + "needle" + "y" * 50, "needle", "x" * 191 + "needle" + "..."),
        # Near the end, and somewhere between.
        ("x" * 300 + "NEEDLE" + "y" * 9, "needle", "..." + "x" * 182 + "NEEDLE" + "y" * 9),
        ("x" * 300 + "needle" + "y" * 300, "needle", "..." + "x" * 94 + "needle" + "y" * 94 + "..."),
        ("x" * 192 + "needle" + "y" * 50, "Needle", "..." + "x" * 141 + "needle" + "y" * 50),
        # The space before a line is not shown, and does not count.
        (" " * 500 + "needle" + "y" * 300, "needle", "needle" + "y" * 191 + "..."),
        (" " * 500 + "a" + "y" * 300, "  a", "a" + "y" * 196 + "..."),
        # A query that is longer than what is shown: its beginning.
        ("x" * 50 + "ab" * 150 + "y" * 50, "ab" * 150, "..." + "ab" * 97 + "..."),
        # Characters that are longer without upper and lower case.
        ("\u00df" * 300 + "needle" + "\ufb03" * 300, "NEEDLE", "..." + "\u00df" * 94 + "needle" + "\ufb03" * 94 + "..."),
        ("x" * 300 + "Stra\u00dfe" + "y" * 300, "STRASSE", "..." + "x" * 94 + "Stra\u00dfe" + "y" * 94 + "..."),
    ],
)
def test_a_long_line_is_cut_around_the_match(sandbox: Path, line: str, query: str, shown: str) -> None:
    (sandbox / "long.log").write_text(f"first\n{line}\n", encoding="utf-8")
    search = make_file_search(sandbox)
    assert len(shown) <= 200
    assert search.invoke({"query": query, "pattern": "*.log"}) == f"long.log:2: {shown}"


def _link(path: Path, target: Path) -> None:
    """A symlink to ``target``, or on Windows a junction, which needs no special rights."""
    if sys.platform == "win32" and target.is_dir():
        import _winapi

        _winapi.CreateJunction(str(target), str(path))
        return
    try:
        os.symlink(target, path, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this system")


@pytest.fixture
def linked(sandbox: Path) -> Iterator[Path]:
    """The sandbox with a link that leads back to it and one that leads outside."""
    links = [sandbox / "sub" / "again", sandbox / "out"]
    (sandbox.parent / "elsewhere").mkdir()
    (sandbox.parent / "elsewhere" / "c.txt").write_text("widget secret\n", encoding="utf-8")
    for link, target in zip(links, (sandbox, sandbox.parent / "elsewhere"), strict=True):
        _link(link, target)
    yield sandbox
    for link in links:  # so that nobody who tidies up goes through them
        os.rmdir(link) if sys.platform == "win32" else link.unlink()


@pytest.mark.parametrize("pattern", ["*", "**", "**/*", "*.*", "**/**/*", "./**/*"])
@pytest.mark.parametrize("include_hidden", [False, True])
def test_search_enters_no_linked_folder(linked: Path, pattern: str, include_hidden: bool) -> None:
    search = make_file_search(linked, include_hidden=include_hidden, max_files=50)
    assert search.invoke({"query": "widget", "pattern": pattern}) == (
        "a.txt:2: Beta widget\nsub/b.md:1: another WIDGET here"
    )
    assert search.invoke({"query": "zebra", "pattern": pattern}) == "No matches for 'zebra' in 2 file(s)."


@pytest.mark.parametrize("pattern", ["again/*", "sub/again/**", "out/*.txt", "**/again/*.txt"])
def test_a_linked_folder_is_not_entered_by_its_name_either(linked: Path, pattern: str) -> None:
    result = make_file_search(linked).invoke({"query": "widget", "pattern": pattern})
    assert result == "No matches for 'widget' in 0 file(s)."


def test_search_reads_a_linked_file_inside_the_sandbox(sandbox: Path) -> None:
    _link(sandbox / "z.txt", sandbox / "a.txt")
    result = make_file_search(sandbox).invoke({"query": "widget", "pattern": "*.txt"})
    assert result == "a.txt:2: Beta widget\nz.txt:2: Beta widget"


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        ("*", "a.txt b.txt n/a.txt n/deep/a.txt n/deep/c.md x[1].md"),
        ("**", "a.txt b.txt n/a.txt n/deep/a.txt n/deep/c.md x[1].md"),
        (".", "a.txt b.txt n/a.txt n/deep/a.txt n/deep/c.md x[1].md"),
        ("a.txt", "a.txt n/a.txt n/deep/a.txt"),
        ("./a.txt", "a.txt n/a.txt n/deep/a.txt"),
        ("n/*.txt", "n/a.txt"),
        ("n/**", "n/a.txt n/deep/a.txt n/deep/c.md"),
        ("n/**/*.txt", "n/a.txt n/deep/a.txt"),
        ("**/deep/*", "n/deep/a.txt n/deep/c.md"),
        ("*/*", "n/a.txt n/deep/a.txt n/deep/c.md"),
        ("?/*/c.*", "n/deep/c.md"),
        ("[!a].txt", "b.txt"),
        ("[bc].*", "b.txt n/deep/c.md"),
        ("x[[]1].md", "x[1].md"),
        ("x[1].md", ""),
        ("n", ""),
        ("n/", ""),
        ("a.txt/**", ""),
        ("nowhere/*.txt", ""),
        (".hidden/*", ""),
    ],
)
def test_what_a_pattern_selects(tmp_path: Path, pattern: str, expected: str) -> None:
    for name in ("a.txt", "b.txt", "x[1].md", "n/a.txt", "n/deep/a.txt", "n/deep/c.md", ".hidden/a.txt"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("hit\n", encoding="utf-8")
    result = make_file_search(tmp_path).invoke({"query": "hit", "pattern": pattern})
    found = [line.split(":")[0] for line in result.splitlines() if not line.startswith("No matches")]
    assert found == expected.split()


def test_the_case_of_a_pattern_counts_where_it_does_for_file_names(tmp_path: Path) -> None:
    (tmp_path / "Notes.TXT").write_text("hit\n", encoding="utf-8")
    ignored = (tmp_path / "notes.txt").exists()  # Windows, and most Macs
    search = make_file_search(tmp_path)
    found = "Notes.TXT:1: hit" if ignored else "No matches for 'hit' in 0 file(s)."
    assert search.invoke({"query": "hit", "pattern": "notes.txt"}) == found
    if sys.platform == "win32":
        assert search.invoke({"query": "hit", "pattern": "*.txt"}) == found
    assert search.invoke({"query": "hit", "pattern": "*.TXT"}) == "Notes.TXT:1: hit"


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


def test_a_note_that_cannot_be_saved_does_not_erase_the_others(tmp_path: Path) -> None:
    path = tmp_path / "notes.json"
    store = NotesStore(path)
    store.add("precious")
    with pytest.raises(ToolError, match="cannot be stored"):
        store.add("lone surrogate \ud800")
    assert [note.text for note in store.all()] == ["precious"]
    assert [note.text for note in NotesStore(path).all()] == ["precious"]


@pytest.mark.parametrize("content", ['{"a": 1}', "[1]", '[{"id": 1}]', "not json"])
def test_a_damaged_notes_file_is_reported_by_name(tmp_path: Path, content: str) -> None:
    path = tmp_path / "notes.json"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ValueError, match="notes.json.* is not a valid notes file"):
        NotesStore(path)
    with pytest.raises(ValueError, match="Cannot read notes file"):
        NotesStore(tmp_path)  # a directory


# --- default registry -------------------------------------------------------


def test_default_registry_contains_every_builtin(sandbox: Path) -> None:
    registry = default_registry(sandbox)
    assert [item.name for item in registry.tools()] == [
        "add_note",
        "calculator",
        "current_time",
        "list_notes",
        "read_file",
        "search_files",
        "search_notes",
    ]
    result = registry.execute(ToolCall("c1", "calculator", {"expression": "6 * 7"}))
    assert (result.content, result.is_error) == ("42", False)


def test_search_says_when_there_are_more_matches_than_it_returns(tmp_path: Path) -> None:
    (tmp_path / "a.log").write_text("".join(f"error {n}\n" for n in range(30)), encoding="utf-8")
    search = make_file_search(tmp_path)

    lines = search.invoke({"query": "error"}).splitlines()
    assert len(lines) == 21
    assert lines[19] == "a.log:20: error 19"
    assert lines[20] == (
        "(Stopped after 20 matching lines; there are more. "
        "Use a larger max_results (up to 100) or a narrower query.)"
    )
    # Exactly as many as asked for, or fewer: the list is complete and says nothing.
    assert len(search.invoke({"query": "error", "max_results": 30}).splitlines()) == 30
    assert len(search.invoke({"query": "error 1"}).splitlines()) == 11


def test_search_finds_the_extra_match_in_a_later_file(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hit\n", encoding="utf-8")
    search = make_file_search(tmp_path)
    assert search.invoke({"query": "hit", "max_results": 1}) == "a.txt:1: hit"
    (tmp_path / "b.txt").write_text("no\nhit\n", encoding="utf-8")
    assert "there are more" in search.invoke({"query": "hit", "max_results": 1})


def test_search_at_the_largest_limit_does_not_ask_for_a_larger_one(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hit\n" * 101, encoding="utf-8")
    last = make_file_search(tmp_path).invoke({"query": "hit", "max_results": 100}).splitlines()[-1]
    assert last == "(Stopped after 100 matching lines; there are more. Use a narrower query.)"


def test_search_reports_both_limits(tmp_path: Path) -> None:
    for name in ("a.txt", "b.txt", "c.txt"):
        (tmp_path / name).write_text("hit\nhit\n", encoding="utf-8")
    text = make_file_search(tmp_path, max_files=2).invoke({"query": "hit", "max_results": 1})
    assert "there are more" in text
    assert "Stopped after 2 files" in text


@pytest.mark.parametrize("line_length", [10, 70, 199, 215, 1500])
@pytest.mark.parametrize("max_results", [5, 20, 100])
@pytest.mark.parametrize("max_output_chars", [600, 4000, 9000])
def test_search_never_loses_the_notice_to_the_output_limit(
    tmp_path: Path, line_length: int, max_results: int, max_output_chars: int
) -> None:
    (tmp_path / "a.log").write_text(
        "".join(f"error {n} ".ljust(line_length, "x") + "\n" for n in range(500)), encoding="utf-8"
    )
    registry = ToolRegistry([make_file_search(tmp_path)], max_output_chars=max_output_chars)
    call = ToolCall("c1", "search_files", {"query": "error", "max_results": max_results})
    content = registry.execute(call).content

    assert len(content) <= max_output_chars and "[truncated" not in content
    *matches, note = content.split("\n")
    assert note.startswith(f"(Stopped after {len(matches)} matching lines") and "there are more" in note
    # Whole lines, from the first one on, and never fewer than would have fitted.
    lines = [f"error {n} ".ljust(line_length, "x").strip() for n in range(len(matches))]
    expected = [line if len(line) <= 200 else line[:197] + "..." for line in lines]
    assert matches == [f"a.log:{n}: {text}" for n, text in enumerate(expected, start=1)]
    if len(matches) < max_results:
        assert "because the result is full" in note and "max_results" not in note
        assert len(content) + len(matches[-1]) + 1 > max_output_chars - 2


def test_a_search_that_is_complete_but_too_long_says_so(tmp_path: Path) -> None:
    for name in ("a.txt", "b.txt", "c.txt"):
        (tmp_path / name).write_text(("hit " + "x" * 190 + "\n") * 15, encoding="utf-8")
    registry = ToolRegistry([make_file_search(tmp_path, max_files=2)])
    content = registry.execute(
        ToolCall("c1", "search_files", {"query": "hit", "max_results": 50})
    ).content
    last = content.splitlines()[-1]
    assert len(content) <= 4000 and "because the result is full; there are more" in last
    assert last.endswith("Stopped after 2 files; use a narrower pattern.)")


def test_a_search_result_that_fits_exactly_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hit one\nhit two\n", encoding="utf-8")
    text = "a.txt:1: hit one\na.txt:2: hit two"
    call = ToolCall("c1", "search_files", {"query": "hit"})
    for spare in (0, 1):
        registry = ToolRegistry([make_file_search(tmp_path)], max_output_chars=len(text) + spare)
        assert registry.execute(call).content == text
