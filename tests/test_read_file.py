"""Tests for the read_file built-in and the sandbox checks it shares with search_files."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from mini_agent.builtins import make_file_reader, make_file_search
from mini_agent.builtins.files import MAX_FILE_BYTES, MAX_READ_CHARS
from mini_agent.tools import ToolError, ToolRegistry
from mini_agent.types import ToolCall


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    root = tmp_path / "sandbox"
    (root / "sub").mkdir(parents=True)
    (root / "a.txt").write_text("one\ntwo\nthree\nfour\n", encoding="utf-8")
    (root / "sub" / "b.md").write_text("nested", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("secret\n", encoding="utf-8")
    return root


def _read(sandbox: Path, path: str, **arguments: Any) -> str:
    return make_file_reader(sandbox).invoke({"path": path, **arguments})


def test_reads_whole_files_and_line_ranges(sandbox: Path) -> None:
    assert _read(sandbox, "a.txt") == "a.txt: lines 1-4 of 4\none\ntwo\nthree\nfour"
    assert _read(sandbox, "sub/b.md") == "sub/b.md: lines 1-1 of 1\nnested"
    assert _read(sandbox, "a.txt", start_line=2, end_line=3) == "a.txt: lines 2-3 of 4\ntwo\nthree"
    assert _read(sandbox, "a.txt", start_line=4, end_line=99) == "a.txt: lines 4-4 of 4\nfour"


@pytest.mark.parametrize(
    ("arguments", "fragment"),
    [
        ({"start_line": 0}, "start_line must be at least 1"),
        ({"start_line": 3, "end_line": 2}, "end_line must not be before start_line"),
        ({"start_line": 5}, r"start_line 5 is past the end: 'a.txt' has 4 line\(s\)"),
        ({"start_line": True}, "expected integer, got bool"),
    ],
)
def test_bad_ranges_are_explained(sandbox: Path, arguments: dict[str, Any], fragment: str) -> None:
    with pytest.raises(ToolError, match=fragment):
        _read(sandbox, "a.txt", **arguments)


@pytest.mark.parametrize(
    "path",
    ["../outside.txt", "..\\outside.txt", "sub/../../outside.txt", "/etc/hostname", "C:\\x", "\\\\host\\s\\x"],
)
def test_paths_that_leave_the_sandbox_are_rejected(sandbox: Path, path: str) -> None:
    with pytest.raises(ToolError, match="must be a relative path inside the sandbox"):
        _read(sandbox, path)


@pytest.mark.parametrize(("path", "fragment"), [
    ("missing.txt", "no such file"),
    ("sub", "no such file"),
    ("a\x00b", "Cannot read"),
    ("  ", "must not be empty"),
])  # fmt: skip
def test_unusable_paths_are_errors_that_do_not_reveal_the_real_location(
    sandbox: Path, path: str, fragment: str
) -> None:
    with pytest.raises(ToolError, match=fragment) as caught:
        _read(sandbox, path)
    assert str(sandbox.parent) not in str(caught.value)


def test_symlinks_may_not_leave_the_sandbox(sandbox: Path) -> None:
    try:
        os.symlink(sandbox.parent / "outside.txt", sandbox / "escape.txt")
        os.symlink(sandbox.parent, sandbox / "up", target_is_directory=True)
        os.symlink(sandbox / "a.txt", sandbox / "inside.txt")
        os.symlink("loop.txt", sandbox / "loop.txt")
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this system")
    for path in ("escape.txt", "up/outside.txt", "up/does-not-exist.txt"):
        with pytest.raises(ToolError, match="outside the sandbox"):
            _read(sandbox, path)
    with pytest.raises(ToolError, match="Cannot read 'loop.txt'"):
        _read(sandbox, "loop.txt")
    assert _read(sandbox, "inside.txt", end_line=1) == "inside.txt: lines 1-1 of 4\none"
    search = make_file_search(sandbox)
    assert search.invoke({"query": "secret", "pattern": "up/*"}).startswith("No matches")


def test_size_encoding_and_empty_files(sandbox: Path) -> None:
    (sandbox / "limit.txt").write_bytes(b"x" * MAX_FILE_BYTES)
    (sandbox / "big.txt").write_bytes(b"x" * (MAX_FILE_BYTES + 1))
    (sandbox / "latin.txt").write_bytes("café".encode("latin-1"))
    (sandbox / "empty.txt").write_bytes(b"")
    (sandbox / "windows.txt").write_bytes(b"\xef\xbb\xbfa\r\nb\r\n")

    assert "lines 1-1 of 1 (line cut from 1000000" in _read(sandbox, "limit.txt")
    with pytest.raises(ToolError, match="larger than 1000000 bytes"):
        _read(sandbox, "big.txt")
    with pytest.raises(ToolError, match="not UTF-8 text"):
        _read(sandbox, "latin.txt")
    assert _read(sandbox, "empty.txt") == "empty.txt: empty file"
    assert _read(sandbox, "windows.txt") == "windows.txt: lines 1-2 of 2\na\nb"


def test_long_files_can_be_read_page_by_page(sandbox: Path) -> None:
    lines = [f"line {n} " + "x" * 90 for n in range(1, 101)]
    (sandbox / "long.txt").write_text("\n".join(lines), encoding="utf-8")

    collected: list[str] = []
    start: int | None = 1
    while start is not None:
        header, *body = _read(sandbox, "long.txt", start_line=start).split("\n")
        assert body and len("\n".join(body)) <= MAX_READ_CHARS
        collected += body
        start = len(collected) + 1 if f"(continue with start_line={len(collected) + 1})" in header else None
    assert collected == lines


@pytest.mark.parametrize("max_output_chars", [300, 1000, 4000, 20_000])
@pytest.mark.parametrize("path", ["long.txt", "./" * 300 + "long.txt"])
def test_the_header_is_true_whatever_the_output_limit_is(
    sandbox: Path, path: str, max_output_chars: int
) -> None:
    if len(path) + 150 > max_output_chars:
        pytest.skip("not even the header fits")
    lines = [f"line {n} " + "x" * 90 for n in range(1, 61)]
    (sandbox / "long.txt").write_text("\n".join(lines), encoding="utf-8")
    registry = ToolRegistry([make_file_reader(sandbox)], max_output_chars=max_output_chars)

    collected: list[str] = []
    while len(collected) < len(lines):
        start = len(collected) + 1
        call = ToolCall("c1", "read_file", {"path": path, "start_line": start})
        header, *body = registry.execute(call).content.split("\n")
        assert body and f"lines {start}-{start + len(body) - 1} of 60" in header
        assert body == lines[start - 1 : start - 1 + len(body)]  # nothing is cut off at the end
        collected += body
        assert ("continue with start_line=" in header) == (len(collected) < len(lines))
